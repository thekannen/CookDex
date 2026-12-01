from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from cookdex import organize_apply
from cookdex.reporting import read_results


@pytest.fixture(autouse=True)
def _pending_repoints_in_tmp(tmp_path, monkeypatch):
    """Keep the pending-repoint notes out of the repo's cache folder."""
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path / "checkpoints"))


class FakeMealie:
    def __init__(self) -> None:
        self.items = {
            "tags": [
                {"id": "t1", "name": "Salad", "groupId": "g", "recipeCount": 3},
                {"id": "t2", "name": "salads", "groupId": "g", "recipeCount": 1},
                {"id": "t3", "name": "indian food", "groupId": "g", "recipeCount": 2},
                {"id": "t4", "name": "Parser: Needs Review", "groupId": "g", "recipeCount": 0},
            ],
            "categories": [],
            "tools": [{"id": "x1", "name": "Dutch Oven", "groupId": "g", "recipeCount": 0}],
        }
        self.calls: list[tuple] = []

    def get_organizer_items(self, kind):
        return [dict(i) for i in self.items[kind]]

    def list_tools(self):
        return [dict(i) for i in self.items["tools"]]

    def rename_organizer_item(self, kind, item_id, name):
        self.calls.append(("rename", kind, item_id, name))

    def merge_organizer_item(self, kind, source, target):
        self.calls.append(("merge", kind, source, target))

    def merge_tool(self, source, target):
        self.calls.append(("merge", "tools", source, target))

    def delete_organizer_item(self, kind, item_id):
        self.calls.append(("delete", kind, item_id))

    def list_cookbooks(self):
        return [{"id": "cb-salads", "name": "Salads", "queryFilterString": 'tags.id IN ["t2"]'}]

    def request_json(self, method, path, params=None, **kwargs):
        # Recipes per tool, the way the provider counts them (Mealie's own
        # recipeCount for tools is always 0).
        assert (method, path) == ("GET", "/recipes") and params["queryFilter"].startswith("tools.id IN")
        return {"total": self.tool_uses.get(params["queryFilter"].split('"')[1], 0), "items": []}

    tool_uses: dict = {}

    # Like Mealie v3.28: no unused lists and no label merge route. A v3.29
    # fake fills ``empty`` with the ids its unused lists return.
    empty: dict = {}

    def get_empty(self, path):
        ids = self.empty.get(path)
        return None if ids is None else [{"id": item_id} for item_id in ids]

    def merge_label(self, source, target):
        if not self.empty:
            return None
        self.calls.append(("label-merge", source, target))
        return {"id": target}

    def get_cookbook(self, cookbook_id):
        return dict(next(c for c in self.list_cookbooks() if str(c["id"]) == cookbook_id))

    def update_cookbook(self, cookbook):
        self.calls.append(("cookbook", cookbook["queryFilterString"]))


def _plan(monkeypatch, tmp_path, changes) -> Path:
    results = tmp_path / "results.jsonl"
    monkeypatch.setenv("COOKDEX_APPLY_PLAN", json.dumps({"organize": {"changes": changes}}))
    monkeypatch.setenv("COOKDEX_RESULT_PATH", str(results))
    return results


def test_applies_renames_merges_and_deletes(monkeypatch, tmp_path):
    client = FakeMealie()
    results = _plan(monkeypatch, tmp_path, [
        {"op": "delete", "kind": "tags", "id": "t4", "name": "Parser: Needs Review"},
        {"op": "merge", "kind": "tags", "id": "t2", "name": "salads", "target_id": "t1", "target_name": "Salad"},
        {"op": "rename", "kind": "tags", "id": "t3", "name": "indian food", "to": "Indian"},
    ])

    result = organize_apply.run(client, dry_run=False)

    assert result["applied"] == 3
    # Merges run first, then deletes, then renames.
    assert [c[0] for c in client.calls if c[0] != "cookbook"] == ["merge", "delete", "rename"]
    assert ("cookbook", 'tags.id IN ["t1"]') in client.calls
    items = next(e["items"] for e in read_results(results) if e.get("kind") == "taxonomy_change")
    assert {i["op"]: i["status"] for i in items} == {"rename": "applied", "merge": "applied", "delete": "applied"}


def _last_summary(capsys):
    line = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[summary] ")][-1]
    return json.loads(line.removeprefix("[summary] "))


_MERGE_SALADS = {"op": "merge", "kind": "tags", "id": "t2", "name": "salads", "target_id": "t1", "target_name": "Salad"}


def test_merge_with_unreadable_cookbooks_counts_as_failed(monkeypatch, tmp_path, capsys):
    client = FakeMealie()

    def cookbooks_down():
        raise requests.HTTPError("GET /households/cookbooks failed (500)")

    client.list_cookbooks = cookbooks_down
    _plan(monkeypatch, tmp_path, [_MERGE_SALADS])

    result = organize_apply.run(client, dry_run=False)

    assert result["applied"] == 1
    assert result["cookbooks_failed"] == 1
    assert _last_summary(capsys)["Merges Unchecked In Cookbooks"] == 1

    # The merge worked, but the run still exits nonzero.
    monkeypatch.setattr(organize_apply, "MealieApiClient", lambda *_a, **_k: client)
    monkeypatch.setattr(organize_apply, "resolve_mealie_url", lambda: "http://mealie.test/api")
    monkeypatch.setattr(organize_apply, "resolve_mealie_api_key", lambda required=False: "token")
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setattr("sys.argv", ["organize_apply"])
    assert organize_apply.main() == 1


def test_failed_cookbook_repoint_shows_in_summary(monkeypatch, tmp_path, capsys):
    client = FakeMealie()

    def update_fails(cookbook):
        raise requests.HTTPError("PUT failed (500)")

    client.update_cookbook = update_fails
    _plan(monkeypatch, tmp_path, [_MERGE_SALADS])

    result = organize_apply.run(client, dry_run=False)

    assert result["cookbooks_failed"] == 1
    assert _last_summary(capsys)["Cookbooks Failed"] == 1


def test_skips_changes_that_no_longer_fit(monkeypatch, tmp_path):
    client = FakeMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "rename", "kind": "tags", "id": "t3", "name": "old name", "to": "Indian"},
        {"op": "rename", "kind": "tags", "id": "t2", "name": "salads", "to": "salad"},
        {"op": "delete", "kind": "tags", "id": "gone", "name": "Gone"},
    ])

    result = organize_apply.run(client, dry_run=False)

    assert result["applied"] == 0
    reasons = [i["error"] for i in result["items"]]
    assert "no longer exists" in reasons[0]  # deletes run before renames
    assert "renamed" in reasons[1]
    assert "already exists" in reasons[2]
    assert client.calls == []


def test_dry_run_writes_nothing(monkeypatch, tmp_path):
    client = FakeMealie()
    _plan(monkeypatch, tmp_path, [{"op": "delete", "kind": "tools", "id": "x1", "name": "Dutch Oven"}])
    result = organize_apply.run(client, dry_run=True)
    assert result["items"][0]["status"] == "planned"
    assert client.calls == []


def test_organize_list_suggests_merges_and_counts(monkeypatch):
    from cookdex.webui_server.routers import organize

    from cookdex.providers import MealieProvider

    client = FakeMealie()
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    payload = organize.list_organizers("tags", _session={}, services=None)
    by_name = {i["name"]: i for i in payload["items"]}
    assert by_name["salads"]["merge_into"] == {"id": "t1", "name": "Salad"}
    assert by_name["Salad"]["merge_into"] is None
    assert payload["unused"] == 1
    assert payload["suggested_merges"] == 1


def test_organize_apply_task_validates_plan():
    from cookdex.webui_server.tasks import TaskRegistry

    registry = TaskRegistry()
    ok = registry.build_execution("organize-apply", {"dry_run": False, "plan": {"organize": {"changes": [
        {"op": "merge", "kind": "tags", "id": "t2", "name": "salads", "target_id": "t1", "target_name": "Salad"},
    ]}}})
    assert ok.dangerous_requested is True
    assert "COOKDEX_APPLY_PLAN" in ok.env
    with pytest.raises(ValueError):
        registry.build_execution("organize-apply", {"plan": {"organize": {"changes": [{"op": "drop", "kind": "tags"}]}}})


class FakeCookbookMealie(FakeMealie):
    def __init__(self) -> None:
        super().__init__()
        self.cookbooks = [
            {"id": "c1", "name": "Salads", "description": "", "queryFilterString": 'tags.id IN ["t1"]', "public": False, "position": 1},
            {"id": "c2", "name": "Old Book", "description": "", "queryFilterString": 'tags.id IN ["t3"]', "public": False, "position": 2},
        ]

    def list_cookbooks(self):
        return [dict(c) for c in self.cookbooks]

    def request_json(self, method, path, params=None, json=None, timeout=None):
        if method == "GET" and path == "/recipes":
            rule = params["queryFilter"]
            if "bogus" in rule:
                import requests

                response = requests.Response()
                response.status_code = 400
                raise requests.HTTPError(response=response)
            total = 3 if "t1" in rule else 0
            return {"total": total, "items": [{"name": "Caesar Salad"}] * min(total, params["perPage"])}
        if method == "POST" and path == "/households/cookbooks":
            self.calls.append(("cookbook-create", json["name"], json["queryFilterString"]))
            return {"id": "c-new", **json}
        if method == "PUT" and path.startswith("/households/cookbooks/"):
            self.calls.append(("cookbook-update", path.rsplit("/", 1)[1], json["name"]))
            return json
        raise AssertionError((method, path))

    def _request_raw(self, method, path, **kwargs):
        self.calls.append(("cookbook-delete", path.rsplit("/", 1)[1]))


def test_cookbook_changes_apply(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeCookbookMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "create", "kind": "cookbooks", "id": "new-1", "name": "Weeknight",
         "to": {"name": "Weeknight", "rule": 'tags.id IN ["t2"]', "description": "Fast", "public": True, "position": 3}},
        {"op": "update", "kind": "cookbooks", "id": "c1", "name": "Salads",
         "to": {"name": "Big Salads", "rule": 'tags.id IN ["t1"]', "position": 1}},
        {"op": "delete", "kind": "cookbooks", "id": "c2", "name": "Old Book"},
        {"op": "update", "kind": "cookbooks", "id": "c9", "name": "Gone", "to": {"name": "Gone"}},
    ])

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    assert result["applied"] == 3
    assert ("cookbook-create", "Weeknight", 'tags.id IN ["t2"]') in client.calls
    assert ("cookbook-update", "c1", "Big Salads") in client.calls
    assert ("cookbook-delete", "c2") in client.calls
    assert result["items"][-1]["status"] == "skipped"


def test_cookbook_list_and_preview_count_matches(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeCookbookMealie()
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    listing = organize.list_cookbooks(_session={}, services=None)
    assert [(c["name"], c["matches"]) for c in listing["items"]] == [("Salads", 3), ("Old Book", 0)]

    preview = organize.preview_cookbook_rule(organize.RulePreviewRequest(rule='tags.id IN ["t1"]'), _session={}, services=None)
    assert preview["matches"] == 3 and preview["sample"] == ["Caesar Salad"] * 3
    bad = organize.preview_cookbook_rule(organize.RulePreviewRequest(rule='bogus.id IN ["x"]'), _session={}, services=None)
    assert bad["matches"] is None and "couldn't read this filter" in bad["error"]


class FakeLabelMealie(FakeMealie):
    def __init__(self) -> None:
        super().__init__()
        self.labels = [
            {"id": "l1", "name": "Produce", "color": "#4caf50"},
            {"id": "l2", "name": "produce", "color": "#00ff00"},
            {"id": "l3", "name": "Unused", "color": "#999999"},
        ]
        self.foods = [
            {"id": "f1", "name": "onion", "labelId": "l1"},
            {"id": "f2", "name": "garlic", "labelId": "l2"},
            {"id": "f3", "name": "salt", "labelId": None},
        ]

    def list_labels(self):
        return [dict(label) for label in self.labels]

    def list_foods(self):
        return [dict(food) for food in self.foods]

    def create_label(self, name, color="#959595"):
        self.calls.append(("label-create", name, color))
        return {"id": "l-new", "name": name, "color": color}

    def update_label(self, label):
        self.calls.append(("label-update", label["id"], label["name"], label["color"]))
        return label

    def delete_label(self, label_id):
        self.calls.append(("label-delete", label_id))

    def update_food(self, food):
        self.calls.append(("food-label", food["id"], food["labelId"]))
        return food


def test_label_changes_apply_and_merge_foods(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeLabelMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "merge", "kind": "labels", "id": "l2", "name": "produce", "target_id": "l1", "target_name": "Produce"},
        {"op": "update", "kind": "labels", "id": "l1", "name": "Produce", "to": {"name": "Fruit & Veg", "color": "#2e7d32"}},
        {"op": "delete", "kind": "labels", "id": "l3", "name": "Unused"},
        {"op": "create", "kind": "labels", "id": "new-1", "name": "Bakery", "to": {"name": "Bakery", "color": "not-a-color"}},
    ])

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    assert result["applied"] == 4
    assert ("food-label", "f2", "l1") in client.calls  # garlic moved before its label is deleted
    assert client.calls.index(("food-label", "f2", "l1")) < client.calls.index(("label-delete", "l2"))
    assert ("label-update", "l1", "Fruit & Veg", "#2e7d32") in client.calls
    assert ("label-create", "Bakery", "#959595") in client.calls  # bad color falls back to Mealie's default


def test_label_list_counts_foods_and_suggests_merges(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeLabelMealie()
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    listing = organize.list_labels(_session={}, services=None)
    by_name = {item["name"]: item for item in listing["items"]}
    assert (by_name["Produce"]["count"], by_name["produce"]["count"], by_name["Unused"]["count"]) == (1, 1, 0)
    assert by_name["produce"]["merge_into"]["name"] in {"Produce", "produce"}
    assert listing["unused"] == 1


class FakeIngredientMealie(FakeMealie):
    """Foods and units, with recipe usage per id."""

    def __init__(self) -> None:
        super().__init__()
        self.food_rows = {
            "f1": {"id": "f1", "name": "onion", "pluralName": "onions", "labelId": None, "aliases": []},
            "f2": {"id": "f2", "name": "onions", "pluralName": None, "labelId": None, "aliases": [{"name": "brown onion"}]},
            "f3": {"id": "f3", "name": "saffron", "pluralName": None, "labelId": None, "aliases": []},
            "f4": {"id": "f4", "name": "unused thing", "pluralName": None, "labelId": None, "aliases": []},
        }
        self.unit_rows = {
            "u1": {"id": "u1", "name": "tablespoon", "abbreviation": "tbsp", "pluralName": "tablespoons", "aliases": []},
            "u2": {"id": "u2", "name": "tbsp", "abbreviation": "", "pluralName": None, "aliases": []},
            "u3": {"id": "u3", "name": "pinch", "abbreviation": "", "pluralName": None, "aliases": []},
        }
        self.uses = {"f1": 5, "f2": 1, "f3": 2, "u1": 4, "u2": 2, "u3": 0}

    def list_foods(self):
        return [dict(row) for row in self.food_rows.values()]

    def list_units(self):
        return [dict(row) for row in self.unit_rows.values()]

    def request_json(self, method, path, params=None, json=None, **kwargs):
        if method == "GET" and path == "/recipes":
            item_id = params["queryFilter"].split('"')[1]
            return {"total": self.uses.get(item_id, 0), "items": []}
        if method == "GET" and path.startswith("/foods/"):
            return dict(self.food_rows[path.rsplit("/", 1)[1]])
        if method == "GET" and path.startswith("/units/"):
            return dict(self.unit_rows[path.rsplit("/", 1)[1]])
        if method == "POST" and path == "/units":
            self.calls.append(("unit-create", json["name"], json["abbreviation"]))
            return {**json, "id": "u-new"}
        raise AssertionError((method, path))

    def update_food(self, food):
        self.calls.append(("food-update", food["id"], food["name"], food["labelId"], [a["name"] for a in food["aliases"]]))
        self.food_rows[food["id"]] = food
        return food

    def update_unit(self, unit):
        self.calls.append(("unit-update", unit["id"], unit["name"], [a["name"] for a in unit["aliases"]]))
        self.unit_rows[unit["id"]] = unit
        return unit

    def merge_food(self, source, target):
        self.calls.append(("food-merge", source, target))
        self.food_rows.pop(source)

    def merge_unit(self, source, target):
        self.calls.append(("unit-merge", source, target))
        self.unit_rows.pop(source)

    def delete_food(self, food_id):
        self.calls.append(("food-delete", food_id))

    def delete_unit(self, unit_id):
        self.calls.append(("unit-delete", unit_id))


def test_food_and_unit_changes_apply_and_keep_aliases(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeIngredientMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "merge", "kind": "foods", "id": "f2", "name": "onions", "target_id": "f1", "target_name": "onion"},
        {"op": "update", "kind": "foods", "id": "f3", "name": "saffron",
         "to": {"name": "Saffron", "plural_name": "", "label_id": "l1", "aliases": ["zafferano", "saffron"]}},
        {"op": "delete", "kind": "foods", "id": "f3", "name": "saffron"},  # renamed first, and still used
        {"op": "merge", "kind": "units", "id": "u2", "name": "tbsp", "target_id": "u1", "target_name": "tablespoon"},
        {"op": "delete", "kind": "units", "id": "u3", "name": "pinch"},
        {"op": "create", "kind": "units", "id": "new-1", "name": "dash", "to": {"name": "dash", "abbreviation": "ds", "aliases": []}},
    ])

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    statuses = {(i["kind"], i["op"], i["name"]): i["status"] for i in result["items"]}
    assert statuses[("foods", "delete", "saffron")] == "skipped"
    assert result["applied"] == 5
    assert ("food-merge", "f2", "f1") in client.calls
    # The merged food's own name and alias stay as aliases of the kept food; "onions" is already its plural.
    assert ("food-update", "f1", "onion", None, ["brown onion"]) in client.calls
    assert ("food-update", "f3", "Saffron", "l1", ["zafferano"]) in client.calls
    # "tbsp" is already the kept unit's abbreviation, so no alias is added.
    assert ("unit-merge", "u2", "u1") in client.calls
    assert not any(c[0] == "unit-update" for c in client.calls)
    assert ("unit-delete", "u3") in client.calls
    assert ("unit-create", "dash", "ds") in client.calls


def test_food_and_unit_lists_count_recipes_and_suggest_merges(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeIngredientMealie()
    client.labels = [{"id": "l1", "name": "Spices", "color": "#ff9800"}]
    client.list_labels = lambda: [dict(label) for label in client.labels]
    client.food_rows["f3"]["labelId"] = "l1"
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))

    foods = {item["name"]: item for item in organize.list_foods(_session={}, services=None)["items"]}
    assert foods["onion"]["count"] == 5
    assert foods["onions"]["merge_into"] == {"id": "f1", "name": "onion"}
    assert foods["saffron"]["label"] == {"name": "Spices", "color": "#ff9800"}

    listing = organize.list_units(_session={}, services=None)
    units = {item["name"]: item for item in listing["items"]}
    assert units["tbsp"]["merge_into"] == {"id": "u1", "name": "tablespoon"}  # its name is another unit's abbreviation
    assert units["pinch"]["count"] == 0 and listing["unused"] == 1


def test_organize_apply_task_limits_create_and_update_by_kind():
    from cookdex.webui_server.tasks import TaskRegistry

    registry = TaskRegistry()
    registry.build_execution("organize-apply", {"plan": {"organize": {"changes": [
        {"op": "update", "kind": "foods", "id": "f1", "name": "onion", "to": {"name": "Onion"}},
        {"op": "create", "kind": "units", "id": "new-1", "name": "dash", "to": {"name": "dash"}},
    ]}}})
    with pytest.raises(ValueError):
        registry.build_execution("organize-apply", {"plan": {"organize": {"changes": [
            {"op": "create", "kind": "foods", "id": "new-1", "name": "leek", "to": {"name": "leek"}},
        ]}}})


def test_merging_a_plural_fills_the_empty_plural_field(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeIngredientMealie()
    client.food_rows["f1"]["pluralName"] = None
    _plan(monkeypatch, tmp_path, [
        {"op": "merge", "kind": "foods", "id": "f2", "name": "onions", "target_id": "f1", "target_name": "onion"},
    ])
    organize_apply.run(client, dry_run=False, provider=MealieProvider(client))
    assert client.food_rows["f1"]["pluralName"] == "onions"
    assert [a["name"] for a in client.food_rows["f1"]["aliases"]] == ["brown onion"]


class FakeCreatingMealie(FakeMealie):
    def create_organizer_item(self, kind, payload):
        self.calls.append(("create", kind, payload["name"]))
        return {"id": f"new-{payload['name']}", "name": payload["name"], "groupId": "g"}


def test_creates_terms_from_a_starter_pack_skipping_ones_that_exist(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeCreatingMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "create", "kind": "tags", "id": "new-tags-Italian", "name": "Italian", "to": {"name": "Italian"}},
        {"op": "create", "kind": "tags", "id": "new-tags-Salads", "name": "Salads", "to": {"name": "Salads"}},
        {"op": "create", "kind": "tools", "id": "new-tools-Wok", "name": "Wok", "to": {"name": "Wok"}},
    ])

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    statuses = {i["name"]: (i["status"], i.get("error")) for i in result["items"]}
    assert statuses["Salads"] == ("skipped", "\"Salad\" already exists.")  # plural of an existing tag
    assert ("create", "tags", "Italian") in client.calls and ("create", "tools", "Wok") in client.calls


def test_starter_packs_follow_backend_capabilities(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.starter_packs import PACKS
    from cookdex.webui_server.routers import organize

    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(FakeMealie()))
    packs = organize.list_starter_packs(_session={}, services=None)["packs"]
    assert {p["kind"] for p in packs} == {"tags", "categories", "tools", "labels"}
    assert all(item["name"] for pack in packs for item in pack["items"])
    assert len({p["id"] for p in PACKS}) == len(PACKS)
    labels = next(p for p in packs if p["kind"] == "labels")
    assert all(item["color"].startswith("#") for item in labels["items"])


def test_tool_counts_come_from_mealies_filter_not_recipe_count(monkeypatch):
    # Mealie reports recipeCount 0 for every tool; trusting it made every tool
    # look unused, and "Delete all unused" would have removed tools in use.
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeMealie()
    client.tool_uses = {"x1": 1954}
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    listing = organize.list_organizers("tools", _session={}, services=None)
    assert listing["items"][0]["count"] == 1954
    assert listing["unused"] == 0


def test_missing_tool_total_falls_back_to_recipe_links():
    from cookdex.providers import MealieProvider

    client = FakeMealie()
    client.request_json = lambda *args, **kwargs: {"items": []}
    client.get_recipes = lambda **kwargs: [{"tools": [{"id": "x1"}]}]
    assert MealieProvider(client).list_terms("tools")[0].count == 1


def test_delete_staged_as_unused_is_skipped_once_recipes_use_it(monkeypatch, tmp_path):
    # Unused deletes run without a backup, so one that gained recipes since it
    # was staged is left alone.
    client = FakeMealie()
    _plan(monkeypatch, tmp_path, [
        {"op": "delete", "kind": "tags", "id": "t4", "name": "Parser: Needs Review", "unused": True},
        {"op": "delete", "kind": "tags", "id": "t3", "name": "indian food", "unused": True},
    ])

    result = organize_apply.run(client, dry_run=False)

    assert result["applied"] == 1
    assert client.calls == [("delete", "tags", "t4")]

@pytest.mark.parametrize('operation', ['delete', 'merge'])
def test_merge_target_cannot_be_removed_in_same_batch(monkeypatch, tmp_path, operation):
    from cookdex.webui_server.tasks import TaskRegistry
    changes = [
        {"op": "merge", "kind": "tags", "id": "t2", "name": "salads", "target_id": "t4", "target_name": "Parser: Needs Review"},
        {"op": operation, "kind": "tags", "id": "t4", "name": "Parser: Needs Review", "unused": True,
         "target_id": "t1", "target_name": "Salad"},
    ]
    client = FakeMealie()
    _plan(monkeypatch, tmp_path, changes)
    with pytest.raises(ValueError, match='merge target'):
        organize_apply.run(client, dry_run=False)
    assert client.calls == []
    with pytest.raises(ValueError, match='merge target'):
        TaskRegistry().build_execution('organize-apply', {'plan': {'organize': {'changes': changes}}})


def test_unused_deletion_preserves_cookbook_filter(monkeypatch, tmp_path):
    client = FakeMealie()
    client.list_cookbooks = lambda: [{'id': 'book', 'name': 'Review', 'queryFilterString': 'tags.id IN ["t4"]'}]
    _plan(monkeypatch, tmp_path, [{'op': 'delete', 'kind': 'tags', 'id': 't4', 'name': 'Parser: Needs Review', 'unused': True}])
    result = organize_apply.run(client, dry_run=False)
    assert result['applied'] == 0
    assert 'cookbook' in result['items'][0]['error'].lower()
    assert not client.calls


def test_unreadable_organizers_are_reported_as_failed_items(monkeypatch, tmp_path):
    client = FakeMealie()
    def unavailable(kind):
        raise requests.ConnectionError('injected outage')
    client.get_organizer_items = unavailable
    _plan(monkeypatch, tmp_path, [{'op': 'rename', 'kind': 'tags', 'id': 't1', 'name': 'Salad', 'to': 'Salad Recipes'}])
    result = organize_apply.run(client, dry_run=False)
    assert result['failed'] == 1
    assert result['items'][0]['status'] == 'error'


@pytest.mark.parametrize("change", [
    {"op": "merge", "kind": "foods", "id": "f2", "name": "garlic clove", "target_id": "f1", "target_name": "garlic"},
    {"op": "merge", "kind": "units", "id": "u2", "name": "tbsp", "target_id": "u1", "target_name": "tablespoon"},
    {"op": "merge", "kind": "labels", "id": "l2", "name": "Produce ", "target_id": "l1", "target_name": "Produce"},
    {"op": "merge", "kind": "tags", "id": "t2", "name": "salads", "target_id": "t1", "target_name": "Salad"},
    {"op": "merge", "kind": "categories", "id": "c2", "name": "Mains", "target_id": "c1", "target_name": "Main"},
    {"op": "merge", "kind": "tools", "id": "k2", "name": "Sheetpan", "target_id": "k1", "target_name": "Sheet Pan"},
    {"op": "rename", "kind": "tags", "id": "t3", "name": "bbq", "to": "BBQ"},
    {"op": "delete", "kind": "cookbooks", "id": "b1", "name": "Old"},
])
def test_organize_apply_backs_up_first_unless_told_not_to(change):
    from cookdex.webui_server.tasks import TaskRegistry

    plan = {"organize": {"changes": [change]}}
    registry = TaskRegistry()
    default = registry.build_execution("organize-apply", {"dry_run": False, "plan": plan})
    skipped = registry.build_execution("organize-apply", {"dry_run": False, "backup_first": False, "plan": plan})
    assert default.pre_commands and "cookdex.mealie_backup" in " ".join(default.pre_commands[0])
    assert skipped.pre_commands == [] or not skipped.pre_commands
    assert skipped.dangerous_requested is True  # still a live run, so approval rules still apply


def test_last_backup_comes_from_cookdexs_own_ledger(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from cookdex import mealie_backup
    from tests.webapp import login as _login
    from tests.webapp import make_app as _make_app

    ledger = tmp_path / "backup_ledger.json"
    monkeypatch.setattr(mealie_backup, "default_ledger_path", lambda: ledger)
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        empty = client.get("/cookdex/api/v1/organize/last-backup").json()
        mealie_backup.write_ledger(ledger, [
            {"name": "a.zip", "kind": "cookdex", "created_at": "2026-10-19T03:00:00Z"},
            {"name": "b.zip", "kind": "pre-change", "created_at": "2026-10-20T15:28:59Z"},
        ])
        latest = client.get("/cookdex/api/v1/organize/last-backup").json()
    assert empty == {"last_backup_at": None}
    assert latest == {"last_backup_at": "2026-10-20T15:28:59Z"}


def test_unused_label_delete_is_rechecked_against_foods(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeLabelMealie()
    client.foods.append({"id": "f4", "name": "basil", "labelId": "l3"})  # "Unused" gained a food after staging
    client.labels.append({"id": "l4", "name": "Empty", "color": "#cccccc"})
    _plan(monkeypatch, tmp_path, [
        {"op": "delete", "kind": "labels", "id": "l3", "name": "Unused", "unused": True},
        {"op": "delete", "kind": "labels", "id": "l4", "name": "Empty", "unused": True},
    ])

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    assert ("label-delete", "l4") in client.calls
    assert ("label-delete", "l3") not in client.calls
    skipped = [item for item in result["items"] if item.get("status") == "skipped"]
    assert [item["id"] for item in skipped] == ["l3"]
    assert "1 food uses it now" in skipped[0]["error"]


# Mealie v3.29: real tool and food counts, its own unused lists (shopping
# lists count as use), and a label merge route. v3.28 behavior is covered by
# the tests above, whose fakes have none of these.


def _no_recipe_counting(*args, **kwargs):
    raise AssertionError("recipes were counted one by one")


def test_tool_counts_come_from_mealie_when_it_computes_them(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeMealie()
    client.items["tools"] = [
        {"id": "x1", "name": "Dutch Oven", "groupId": "g", "recipeCount": 12},
        {"id": "x2", "name": "Sous Vide", "groupId": "g", "recipeCount": 0},
    ]
    client.empty = {"/organizers/tools/empty": ["x2"]}
    client.request_json = _no_recipe_counting
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    listing = organize.list_organizers("tools", _session={}, services=None)
    by_name = {item["name"]: item for item in listing["items"]}
    assert (by_name["Dutch Oven"]["count"], by_name["Sous Vide"]["count"]) == (12, 0)
    assert (by_name["Dutch Oven"]["unused"], by_name["Sous Vide"]["unused"]) == (False, True)
    assert listing["unused"] == 1


def test_tool_counts_of_zero_are_not_trusted_without_the_unused_route(monkeypatch):
    # The same payload from v3.28, where recipeCount is always 0.
    from cookdex.providers import MealieProvider

    client = FakeMealie()
    client.tool_uses = {"x1": 7}
    term = MealieProvider(client).list_terms("tools")[0]
    assert term.count == 7


class FakeIngredientMealie329(FakeIngredientMealie):
    def __init__(self) -> None:
        super().__init__()
        self.food_rows["f5"] = {"id": "f5", "name": "lemons", "pluralName": None, "labelId": None, "aliases": []}
        for food_id, row in self.food_rows.items():
            row["recipeCount"] = self.uses.get(food_id, 0)
        # f4 is unused; f5 has no recipes but is on a shopping list.
        self.empty = {"/foods/empty": ["f4"]}
        self.labels = []

    def list_labels(self):
        return []

    def request_json(self, method, path, params=None, json=None, **kwargs):
        if method == "GET" and path == "/recipes" and "food" in params["queryFilter"]:
            _no_recipe_counting()
        return super().request_json(method, path, params=params, json=json, **kwargs)


def test_food_list_uses_mealies_counts_and_unused_list(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeIngredientMealie329()
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    monkeypatch.setattr(organize, "MAX_COUNTED", 1)  # too many to count one by one; Mealie's counts still apply
    listing = organize.list_foods(_session={}, services=None)
    foods = {item["name"]: item for item in listing["items"]}
    assert foods["onion"]["count"] == 5 and foods["onion"]["unused"] is False
    assert foods["unused thing"]["unused"] is True
    assert foods["lemons"]["count"] == 0 and foods["lemons"]["unused"] is False  # on a shopping list
    assert listing["counted"] and listing["unused"] == 1


def test_food_list_without_mealies_counts_marks_unused_from_recipe_counts(monkeypatch):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeIngredientMealie()
    client.list_labels = lambda: []
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    foods = {item["name"]: item for item in organize.list_foods(_session={}, services=None)["items"]}
    assert foods["unused thing"]["count"] == 0 and foods["unused thing"]["unused"] is True
    assert foods["onion"]["unused"] is False


def test_food_deletes_follow_mealies_unused_list(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeIngredientMealie329()
    _plan(monkeypatch, tmp_path, [
        {"op": "delete", "kind": "foods", "id": "f4", "name": "unused thing", "unused": True},
        {"op": "delete", "kind": "foods", "id": "f5", "name": "lemons", "unused": True},
    ])
    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))
    statuses = {i["name"]: (i["status"], i.get("error", "")) for i in result["items"]}
    assert statuses["unused thing"][0] == "applied"
    assert statuses["lemons"][0] == "skipped" and "shopping list" in statuses["lemons"][1]
    assert ("food-delete", "f4") in client.calls and ("food-delete", "f5") not in client.calls


class FakeLabelMealie329(FakeLabelMealie):
    def __init__(self) -> None:
        super().__init__()
        self.labels.append({"id": "l4", "name": "Deli", "color": "#999999"})
        # l3 is unused; l4 has no foods but a shopping list item uses it.
        self.empty = {"/groups/labels/empty": ["l3"]}


def test_label_list_and_deletes_follow_mealies_unused_list(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeLabelMealie329()
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    listing = organize.list_labels(_session={}, services=None)
    by_name = {item["name"]: item for item in listing["items"]}
    assert (by_name["Deli"]["count"], by_name["Deli"]["unused"]) == (0, False)
    assert by_name["Unused"]["unused"] is True and listing["unused"] == 1

    _plan(monkeypatch, tmp_path, [
        {"op": "delete", "kind": "labels", "id": "l3", "name": "Unused", "unused": True},
        {"op": "delete", "kind": "labels", "id": "l4", "name": "Deli", "unused": True},
    ])
    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))
    statuses = {i["name"]: i["status"] for i in result["items"]}
    assert statuses == {"Unused": "applied", "Deli": "skipped"}
    assert ("label-delete", "l4") not in client.calls


def test_label_merge_uses_mealies_route_when_it_has_one(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    client = FakeLabelMealie329()
    _plan(monkeypatch, tmp_path, [
        {"op": "merge", "kind": "labels", "id": "l2", "name": "produce", "target_id": "l1", "target_name": "Produce"},
    ])
    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))
    assert result["applied"] == 1
    assert ("label-merge", "l2", "l1") in client.calls
    # Mealie moved the foods and deleted the source itself.
    assert not any(c[0] in {"food-label", "label-delete"} for c in client.calls)


def test_unused_tool_delete_is_skipped_when_mealie_says_recipes_use_it(monkeypatch, tmp_path):
    client = FakeMealie()
    client.items["tools"] = [{"id": "x1", "name": "Dutch Oven", "groupId": "g", "recipeCount": 3}]
    client.empty = {"/organizers/tools/empty": []}
    _plan(monkeypatch, tmp_path, [{"op": "delete", "kind": "tools", "id": "x1", "name": "Dutch Oven", "unused": True}])
    result = organize_apply.run(client, dry_run=False)
    assert result["items"][0]["status"] == "skipped"
    assert ("delete", "tools", "x1") not in client.calls


def test_failing_unused_route_falls_back_to_cookdex_checks(monkeypatch):
    from cookdex.providers import MealieProvider

    client = FakeMealie()
    client.tool_uses = {"x1": 2}

    def broken(path):
        raise requests.HTTPError("timed out")

    client.get_empty = broken
    provider = MealieProvider(client)
    assert provider.list_unused("tools") is None
    assert provider.list_terms("tools")[0].count == 2


def test_organizer_a_cookbook_filter_uses_is_not_offered_as_unused(monkeypatch):
    # Mealie won't delete a tag a cookbook's filter names, so the list says why
    # instead of offering "Delete all unused" for it.
    from cookdex.providers import MealieProvider
    from cookdex.webui_server.routers import organize

    client = FakeMealie()
    client.list_cookbooks = lambda: [{"id": "book", "name": "Review", "queryFilterString": 'tags.id IN ["t4"]'}]
    monkeypatch.setattr(organize, "_provider", lambda services: MealieProvider(client))
    payload = organize.list_organizers("tags", _session={}, services=None)
    by_id = {i["id"]: i for i in payload["items"]}
    assert by_id["t4"]["unused"] is False and by_id["t4"]["cookbooks"] == ["Review"]
    assert payload["unused"] == 0


def test_cookbooks_using_matches_names_and_ids():
    from cookdex.cookbook_filters import cookbooks_using

    tag_id = "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    using = cookbooks_using(
        "tags",
        [(tag_id, "Soup"), ("t2", "Holidays Cookbook"), ("t3", "Salad")],
        [("Holidays", 'tags.name IN ["holidays cookbook"]'), ("Soups", f'tags.id IN ["{tag_id}"]'), ("Broken", "nonsense ((")],
    )
    assert using == {"t2": ["Holidays"], tag_id: ["Soups"]}
