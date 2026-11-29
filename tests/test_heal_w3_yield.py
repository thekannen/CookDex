"""Yield cleanup must not invent servings counts, and must report what it did (B8, B29, T17)."""
from __future__ import annotations

import pytest

from cookdex.yield_normalizer import YieldNormalizer, _analyze_recipe, _build_yield_text, _parse_yield_text


@pytest.mark.parametrize(("text", "expected"), [
    ("1 1/2 dozen", 18.0),
    ("½ dozen", 6.0),
    ("1½ dozen cookies", 18.0),
    ("2 dozen", 24.0),
])
def test_dozens_with_fractions(text, expected):
    assert _parse_yield_text(text) == expected


@pytest.mark.parametrize("text", [
    "Makes 1 1/2 cups", "1-1/2 cups", "One 9-inch pie", "9x13 pan", "500 ml", "350g", "Makes 2 9\" pies",
])
def test_amounts_and_pan_sizes_are_not_servings(text):
    assert _parse_yield_text(text) is None
    assert _analyze_recipe({"slug": "r", "recipeYield": text}) is None


def test_half_a_serving_is_never_zero():
    assert _build_yield_text(0.5) == "1 serving"
    action = _analyze_recipe({"slug": "r", "recipeServings": 0.5})
    assert action.new_yield == "1 serving"


class _Client:
    def __init__(self, recipes, fail=()):
        self.recipes = recipes
        self.fail = set(fail)
        self.patched: dict[str, dict] = {}

    def get_recipes(self):
        return list(self.recipes)

    def patch_recipe(self, slug, payload):
        if slug in self.fail:
            raise RuntimeError("boom")
        self.patched[slug] = payload


RECIPES = [
    {"slug": "a", "name": "A", "recipeYield": "", "recipeServings": 4},
    {"slug": "b", "name": "B", "recipeYield": "makes 12"},
    {"slug": "c", "name": "C", "recipeYield": "6 servings", "recipeServings": 6, "recipeYieldQuantity": 0},
    {"slug": "pie", "name": "Pie", "recipeYield": "One 9-inch pie"},
]


def test_dry_run_writes_nothing(tmp_path):
    client = _Client(RECIPES)
    report = YieldNormalizer(client, dry_run=True, apply=True, report_file=tmp_path / "r.json").run()
    assert client.patched == {}
    assert report["summary"]["yield_gaps"] == 3
    assert {a["status"] for a in report["actions"]} == {"planned"}


def test_apply_sends_the_right_fields_and_skips_with_a_reason(tmp_path, capsys):
    client = _Client(RECIPES)
    report = YieldNormalizer(client, dry_run=False, apply=True, report_file=tmp_path / "r.json", workers=2).run()
    assert client.patched == {
        "a": {"recipeYield": "4 servings", "recipeYieldQuantity": 4.0, "recipeServings": 4.0},
        "b": {"recipeYield": "makes 12", "recipeYieldQuantity": 12.0, "recipeServings": 12.0},
        "c": {"recipeYieldQuantity": 6.0},
    }
    assert report["summary"]["applied"] == 3
    assert report["summary"]["skipped"][0]["slug"] == "pie"
    assert "not a servings count" in capsys.readouterr().out


def test_one_failure_does_not_stop_the_others(tmp_path):
    client = _Client(RECIPES, fail={"b"})
    report = YieldNormalizer(client, dry_run=False, apply=True, report_file=tmp_path / "r.json").run()
    assert set(client.patched) == {"a", "c"}
    assert report["summary"]["applied"] == 2
    assert report["summary"]["failed"] == 1
    assert {a["slug"]: a["status"] for a in report["actions"]} == {"a": "ok", "b": "error", "c": "ok"}


class _DB:
    """Applies every update except those for *fail*, as bulk_update_yield counts them."""

    def __init__(self, rows, fail=()):
        self.rows = {r["slug"]: dict(r) for r in rows}
        self.fail = set(fail)
        self.closed = False

    def get_group_id(self):
        return "g"

    def get_recipe_rows(self, _group_id):
        return [dict(r) for r in self.rows.values()]

    def bulk_update_yield(self, updates, *, group_id=None):
        applied = failed = 0
        for u in updates:
            if u["slug"] in self.fail:
                failed += 1
                continue
            row = self.rows[u["slug"]]
            for src, dst in (("recipe_yield", "recipeYield"), ("recipe_yield_quantity", "recipeYieldQuantity"),
                             ("recipe_servings", "recipeServings")):
                if src in u:
                    row[dst] = u[src]
            applied += 1
        return applied, failed

    def close(self):
        self.closed = True


def test_db_mode_reports_the_rows_that_failed(tmp_path, monkeypatch):
    db = _DB(RECIPES, fail={"b"})
    monkeypatch.setattr("cookdex.yield_normalizer.resolve_db_client", lambda: db)
    report = YieldNormalizer(_Client([]), dry_run=False, apply=True, use_db=True,
                             report_file=tmp_path / "r.json").run()
    assert {a["slug"]: a["status"] for a in report["actions"]} == {"a": "ok", "b": "error", "c": "ok"}
    assert report["summary"]["failed"] == 1
    assert db.closed
