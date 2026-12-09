"""Rule tagger: switched-off rules in DB mode, and recipes edited during a run."""
from __future__ import annotations

import cookdex.rule_tagger as rt
from cookdex.rule_tagger import RecipeRuleTagger
from test_rule_tagger import BREAKFAST, _api_run, _FakeMealie


class _FakeDB:
    def __init__(self) -> None:
        self.linked: list[tuple[str, str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_group_id(self):
        return "g1"

    def repair_legacy_ids(self, dry_run):
        return 0

    def lookup_tag_id(self, name, group_id):
        return f"tag-{name}"

    def lookup_category_id(self, name, group_id):
        return f"cat-{name}"

    def lookup_tool_id(self, name, group_id):
        return f"tool-{name}"

    def ensure_tag(self, name, group_id, dry_run):
        raise AssertionError("skip mode never creates")

    ensure_category = ensure_tag
    ensure_tool = ensure_tag

    def find_recipe_ids_by_text(self, group_id, pattern, match_on="both"):
        return ["recipe-1"]

    def find_recipe_ids_by_ingredient(self, group_id, pattern, exclude_pattern="", min_matches=1):
        return ["recipe-1"]

    def find_recipe_ids_by_instruction(self, group_id, pattern):
        return ["recipe-1"]

    def link_tag(self, recipe_id, org_id, dry_run):
        self.linked.append(("tag", recipe_id, org_id))
        return True

    def link_category(self, recipe_id, org_id, dry_run):
        self.linked.append(("category", recipe_id, org_id))
        return True

    def link_tool(self, recipe_id, org_id, dry_run):
        self.linked.append(("tool", recipe_id, org_id))
        return True


def test_db_mode_skips_switched_off_ingredient_and_tool_rules(monkeypatch) -> None:
    db = _FakeDB()
    monkeypatch.setattr(rt, "is_db_enabled", lambda: True)
    monkeypatch.setattr(rt, "MealieDBClient", lambda: db)
    rules = {
        "ingredient_tags": [{"tag": "Thai", "pattern": "lemongrass", "enabled": False}],
        "ingredient_categories": [{"category": "Soup", "pattern": "broth", "enabled": "false"}],
        "text_tags": [],
        "text_categories": [],
        "tool_tags": [
            {"tool": "Air Fryer", "pattern": "air fryer", "enabled": False},
            {"tool": "Wok", "pattern": "wok"},
        ],
    }
    tagger = RecipeRuleTagger(dry_run=False, use_db=True, _rules=rules)
    stats = tagger.run()
    assert db.linked == [("tool", "recipe-1", "tool-Wok")]
    assert stats["ingredient_tags"] == {}
    assert stats["tool_tags"] == {"Wok": 1}


def test_api_save_skips_a_recipe_edited_in_mealie_during_the_run(monkeypatch, tmp_path, capsys) -> None:
    summaries = [
        {"slug": "r1", "name": "Breakfast Hash", "description": "", "tags": [], "updatedAt": "t0"},
        {"slug": "r2", "name": "Breakfast Bowl", "description": "", "tags": [], "updatedAt": "t0"},
    ]
    quick = {"id": "t9", "name": "Quick", "slug": "quick"}
    # Someone tagged r1 "Quick" in Mealie after the list was read.
    client = _FakeMealie(summaries, terms={"tags": [BREAKFAST]}, full={"r1": {"tags": [quick], "updatedAt": "t1"}})
    _tagger, stats = _api_run(monkeypatch, tmp_path, client, {"text_tags": [{"tag": "Breakfast", "pattern": "breakfast"}]})
    assert set(client.patched) == {"r2"}
    assert stats["failed"] == 0
    out = capsys.readouterr().out
    assert "'r1' changed in Mealie during the run" in out
    assert '"Changed During Run": 1' in out


def test_api_save_reads_the_same_instant_written_two_ways_as_unchanged(monkeypatch, tmp_path, capsys) -> None:
    """#253: Mealie 3.32 lists ``+00:00`` but returns ``Z`` for one recipe; that isn't an edit."""
    summary = {"slug": "r1", "name": "Breakfast Hash", "description": "", "tags": [],
               "updatedAt": "2026-11-01T19:42:52.757448+00:00"}
    client = _FakeMealie([summary], terms={"tags": [BREAKFAST]},
                         full={"r1": {"tags": [], "updatedAt": "2026-11-01T19:42:52.757448Z"}})
    _tagger, stats = _api_run(monkeypatch, tmp_path, client, {"text_tags": [{"tag": "Breakfast", "pattern": "breakfast"}]})
    assert set(client.patched) == {"r1"}
    assert "changed in Mealie during the run" not in capsys.readouterr().out


def test_api_save_builds_the_tag_list_from_the_fresh_copy(monkeypatch, tmp_path) -> None:
    quick = {"id": "t9", "name": "Quick", "slug": "quick"}
    summary = {"slug": "r1", "name": "Breakfast Hash", "description": "", "tags": [], "updatedAt": "t0"}
    # The fresh read has a tag the list didn't show (same updatedAt: a list that lagged).
    client = _FakeMealie([summary], terms={"tags": [BREAKFAST]}, full={"r1": {"tags": [quick]}})
    _api_run(monkeypatch, tmp_path, client, {"text_tags": [{"tag": "Breakfast", "pattern": "breakfast"}]})
    assert client.patched["r1"] == {"tags": [quick, BREAKFAST]}


def test_a_timed_out_save_that_mealie_applied_counts_as_saved(monkeypatch, tmp_path, capsys) -> None:
    """R5: the retry saw its own new updatedAt and reported 'changed in Mealie'."""
    import requests

    summary = {"slug": "r1", "name": "Breakfast Hash", "description": "", "tags": [], "updatedAt": "t0"}
    client = _FakeMealie([summary], terms={"tags": [BREAKFAST]})
    first = {"done": False}
    real_patch = client.patch_recipe

    def patch_then_time_out(slug, payload):
        if not first["done"]:
            first["done"] = True
            real_patch(slug, payload)
            client.full[slug] = {"tags": payload["tags"], "updatedAt": "t1"}  # Mealie saved it
            raise requests.ReadTimeout("read timed out")
        return real_patch(slug, payload)

    client.patch_recipe = patch_then_time_out
    _tagger, stats = _api_run(monkeypatch, tmp_path, client, {"text_tags": [{"tag": "Breakfast", "pattern": "breakfast"}]})
    out = capsys.readouterr().out
    assert "changed in Mealie during the run" not in out
    assert stats["failed"] == 0
