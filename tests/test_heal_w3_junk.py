"""Junk filter must not delete real recipes on false positives (B4, B23, B24)."""
from __future__ import annotations

import pytest

from cookdex.recipe_junk_filter import RecipeJunkFilter, _classify_name
from cookdex.recipe_text_cache import normalize_stamp
from tests.fixtures.junk_corpus import page
from tests.test_junk_strength import verdict

# Real recipes with no yield or time, written in languages the English
# cooking words don't cover. The amounts are words, not digits.
FOREIGN_RECIPES = [
    page("Mercimek Çorbası", "mercimek-corbasi", ingredients=["kırmızı mercimek", "soğan", "havuç", "tereyağı"], steps=[
        "Soğanı ve havucu küçük küçük doğrayın, tencereye tereyağını koyup soğanları pembeleşene kadar kavurun.",
        "Yıkanmış mercimeği ekleyip üzerine sıcak su ilave edin ve mercimekler iyice yumuşayana kadar pişirin.",
    ]),
    page("Γεμιστά", "gemista", ingredients=["ντομάτες", "πιπεριές", "ρύζι", "ελαιόλαδο", "αλάτι"], steps=[
        "Κόβουμε το καπάκι από τις ντομάτες και τις πιπεριές και αδειάζουμε προσεκτικά τη σάρκα σε ένα μπολ.",
        "Ανακατεύουμε το ρύζι με τη σάρκα, το ελαιόλαδο και το αλάτι, γεμίζουμε τα λαχανικά και ψήνουμε στο φούρνο.",
    ]),
    page("Tortilla de patatas", "tortilla-de-patatas", ingredients=["patatas", "huevos", "cebolla", "aceite de oliva"], steps=[
        "Pelar las patatas y la cebolla, cortarlas en láminas finas y freírlas a fuego lento en abundante aceite.",
        "Batir los huevos en un cuenco grande, añadir las patatas escurridas, mezclar bien y cuajar por ambos lados.",
    ]),
]


@pytest.mark.parametrize("recipe", FOREIGN_RECIPES, ids=lambda r: r["slug"])
@pytest.mark.parametrize("strength", ["balanced", "strong"])
def test_foreign_recipes_are_reviewed_not_deleted(recipe, strength):
    assert verdict(recipe, strength) != "delete"


def test_ingredient_with_only_amount_and_display_counts():
    recipe = page("Toast", "toast", steps=[], ingredients=[
        {"quantity": 2, "unit": {"name": "slice"}, "display": "2 slices bread", "note": ""},
    ])
    assert verdict(recipe, "cautious") != "delete"
    assert verdict(page("Toast", "toast", steps=[], ingredients=[{"quantity": 1.0}]), "cautious") != "delete"


@pytest.mark.parametrize(("name", "slug"), [
    ("Bishop's Bread", "bishops-bread"),
    ("Store-Bought Pesto Chicken", "store-bought-pesto-chicken"),
    ("Diyarbakir Kebab", "diyarbakir-kebab"),
    ("Chicken à la Carte", "chicken-a-la-carte"),
    ("12 Layer Dip", "12-layer-dip"),
])
def test_names_that_only_contain_a_keyword_are_not_flagged(name, slug):
    assert _classify_name(name, slug) == (None, "")


@pytest.mark.parametrize(("name", "slug", "code"), [
    ("Gift Guide for Cooks", "gift-guide", "keyword"),
    ("Visit Our Shop", "visit-our-shop", "keyword"),
    ("Cart", "cart", "utility"),
    ("15 Dips for Game Day", "15-dips", "listicle"),
])
def test_real_keyword_matches_still_flag(name, slug, code):
    assert _classify_name(name, slug)[0] == code


class _Client:
    def __init__(self, recipes):
        self.recipes = {r["slug"]: r for r in recipes}
        self.deleted = []

    def get_recipes(self):
        return [{"slug": s} for s in self.recipes]

    def get_recipe(self, slug):
        return self.recipes[slug]

    def delete_recipe(self, slug):
        self.deleted.append(slug)


class _Archive:
    def save(self, slug, **_):
        return {"id": slug}

    def forget(self, _id):
        pass


def test_balanced_run_sends_foreign_recipes_to_review(tmp_path):
    client = _Client(FOREIGN_RECIPES)
    report = RecipeJunkFilter(client, apply=True, dry_run=False, strength="balanced",
                              report_file=tmp_path / "r.json", archive=_Archive()).run()
    assert client.deleted == []
    assert report["summary"]["deleted"] == 0


@pytest.mark.parametrize(("copy_stamp", "deleted"), [("2026-11-29T10:00:00", True), ("2026-11-29T10:30:00", False)])
def test_a_page_edited_since_the_scan_isnt_deleted(tmp_path, copy_stamp, deleted):
    """R5: the delete went ahead on the start-of-run verdict."""
    page = {"slug": "click-here", "name": "Click here", "updatedAt": "2026-11-29T10:00:00",
            "recipeIngredient": [], "recipeInstructions": []}
    forgotten = []

    class Archive:
        def save(self, slug, **_):
            return {"id": slug, "updated_at": normalize_stamp(copy_stamp)}  # as it was read just now, via stamp()

        def forget(self, copy_id):
            forgotten.append(copy_id)

    client = _Client([page])
    client.get_recipes = lambda: [dict(page)]
    report = RecipeJunkFilter(client, apply=True, dry_run=False, strength="cautious",
                              report_file=tmp_path / "r.json", archive=Archive()).run()
    assert (client.deleted == ["click-here"]) is deleted
    assert forgotten == ([] if deleted else ["click-here"])
    assert report["summary"]["deleted"] == (1 if deleted else 0)
