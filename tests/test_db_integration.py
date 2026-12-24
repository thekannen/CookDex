"""Direct-database jobs against Mealie's real schema, on SQLite and PostgreSQL.

Every test runs on a fresh database with Mealie's own schema
(tests/fixtures), once each for v3.28, v3.29, which added structured
recipe times, v3.30, which added step durations, v3.31, which dropped
the recipe cook_time column, and v3.32, which added meal plan positions. Mealie v3.33 changed nothing
in the database, so the v3.32 schema stands for it too. SQLite always runs. PostgreSQL runs when
COOKDEX_TEST_PG_URL names a server the tests may create databases on, e.g.
postgresql://mealie:test@127.0.0.1:55432/mealie; CI starts one. Data is
synthetic.

The two engines store ids differently (PostgreSQL ``uuid``, SQLite 32 hex
characters), while the API hands out dashed UUIDs, so tests pass API-style ids
wherever the jobs receive them from the API.
"""
from __future__ import annotations

import functools
import os
import shutil
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

from cookdex.db_client import MealieDBClient, db_config

FIXTURES = Path(__file__).parent / "fixtures"
PG_URL = os.environ.get("COOKDEX_TEST_PG_URL", "").strip()

SCHEMAS = ("3_28", "3_29", "3_30", "3_31", "3_32")
ENGINES = [
    *(pytest.param(("sqlite", v), id=f"sqlite-v{v.replace('_', '.')}") for v in SCHEMAS),
    *(
        pytest.param(
            ("postgres", v),
            id=f"postgres-v{v.replace('_', '.')}",
            marks=pytest.mark.skipif(not PG_URL, reason="set COOKDEX_TEST_PG_URL to run against PostgreSQL"),
        )
        for v in SCHEMAS
    ),
]


class MealieDB:
    """A throwaway Mealie database plus helpers to seed and inspect it."""

    def __init__(self, kind: str, url: str, raw, version: str = "3_28") -> None:
        self.kind = kind
        self.version = version
        self.url = url
        self.raw = raw  # a separate connection, for seeding and checking
        self.config = db_config({"MEALIE_DB_URL": url})

    def native(self, value) -> str:
        parsed = uuid.UUID(str(value))
        return parsed.hex if self.kind == "sqlite" else str(parsed)

    def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        if self.kind == "sqlite":
            query = query.replace("%s", "?")
        cur = self.raw.cursor()
        cur.execute(query, params)
        rows = cur.fetchall() if cur.description else []
        self.raw.commit()
        return rows

    def client(self, group_id: str, monkeypatch) -> MealieDBClient:
        # get_group_id asks Mealie's API which group the token belongs to.
        monkeypatch.setattr(MealieDBClient, "get_group_id", lambda self: group_id)
        return MealieDBClient(self.config)

    # Seeding -------------------------------------------------------------

    def group(self, name: str) -> str:
        gid = uuid.uuid4()
        self.sql("INSERT INTO groups (id, name) VALUES (%s, %s)", (self.native(gid), name))
        return self.native(gid)

    def recipe(self, group_id: str, slug: str, name: str | None = None, **fields) -> str:
        """Add a recipe; returns its id as the API would give it (dashed)."""
        rid = uuid.uuid4()
        name = name or slug.replace("-", " ").title()
        cols = {"id": self.native(rid), "group_id": group_id, "slug": slug, "name": name,
                "name_normalized": name.lower(), **fields}
        marks = ", ".join(["%s"] * len(cols))
        self.sql(f"INSERT INTO recipes ({', '.join(cols)}) VALUES ({marks})", tuple(cols.values()))
        return str(rid)

    def tag(self, group_id: str, name: str, slug: str) -> str:
        tid = self.native(uuid.uuid4())
        self.sql("INSERT INTO tags (id, group_id, name, slug) VALUES (%s, %s, %s, %s)", (tid, group_id, name, slug))
        return tid

    def link_tag(self, recipe_id: str, tag_id: str) -> None:
        self.sql("INSERT INTO recipes_to_tags (recipe_id, tag_id) VALUES (%s, %s)", (self.native(recipe_id), tag_id))

    _ingredient_ids = iter(range(1, 10_000))

    def ingredient(self, recipe_id: str, note: str = "", referenced: str | None = None) -> int:
        iid = next(self._ingredient_ids)
        self.sql(
            "INSERT INTO recipes_ingredients (id, position, recipe_id, note, referenced_recipe_id) VALUES (%s, 0, %s, %s, %s)",
            (iid, self.native(recipe_id), note, self.native(referenced) if referenced else None),
        )
        return iid

    def instruction(self, recipe_id: str, text: str) -> None:
        self.sql(
            "INSERT INTO recipe_instructions (id, recipe_id, position, text) VALUES (%s, %s, 0, %s)",
            (self.native(uuid.uuid4()), self.native(recipe_id), text),
        )

    def has_column(self, table: str, column: str) -> bool:
        if self.kind == "sqlite":
            return any(row[1] == column for row in self.sql(f"PRAGMA table_info({table})"))
        return bool(self.sql("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                             "AND table_name = %s AND column_name = %s", (table, column)))

    def meal_plan(self, group_id: str, recipe_id: str) -> None:
        cols = {"date": "2026-12-02", "entry_type": "dinner", "title": "", "text": "", "group_id": group_id,
                "recipe_id": self.native(recipe_id)}
        if self.has_column("group_meal_plans", "position"):
            cols["position"] = 0  # 3.32 orders entries within a day; NOT NULL, no default
        marks = ", ".join(["%s"] * len(cols))
        self.sql(f"INSERT INTO group_meal_plans ({', '.join(cols)}) VALUES ({marks})", tuple(cols.values()))

    def fail_on(self, event: str, when: str) -> None:
        """Make every *event* (DELETE or UPDATE) on recipes matching *when* fail."""
        if self.kind == "sqlite":
            self.sql(f"CREATE TRIGGER cookdex_fail BEFORE {event} ON recipes WHEN {when} "
                     "BEGIN SELECT RAISE(ABORT, 'blocked by test'); END")
        else:
            self.sql("CREATE FUNCTION cookdex_fail() RETURNS trigger AS $$ "
                     "BEGIN RAISE EXCEPTION 'blocked by test'; END $$ LANGUAGE plpgsql")
            self.sql(f"CREATE TRIGGER cookdex_fail BEFORE {event} ON recipes FOR EACH ROW WHEN ({when}) "
                     "EXECUTE FUNCTION cookdex_fail()")

    def stop_failing(self) -> None:
        if self.kind == "sqlite":
            self.sql("DROP TRIGGER cookdex_fail")
        else:
            self.sql("DROP TRIGGER cookdex_fail ON recipes")

    # Reading ---------------------------------------------------------------

    def slugs(self, group_id: str) -> set[str]:
        return {row[0] for row in self.sql("SELECT slug FROM recipes WHERE group_id = %s", (group_id,))}

    def count(self, table: str, column: str, recipe_id: str) -> int:
        return self.sql(f"SELECT COUNT(*) FROM {table} WHERE {column} = %s", (self.native(recipe_id),))[0][0]


@pytest.fixture(scope="session")
def sqlite_template(tmp_path_factory):
    """An empty SQLite database with Mealie's schema, built once per version. Tests only ever copy it."""
    folder = tmp_path_factory.mktemp("mealie-templates")

    @functools.cache
    def build(version: str) -> Path:
        path = folder / f"v{version}.db"
        conn = sqlite3.connect(path)
        conn.executescript((FIXTURES / f"mealie_v{version}_sqlite_schema.sql").read_text(encoding="utf-8"))
        conn.close()
        return path

    return build


def _pg_url(name: str) -> str:
    return urlunsplit(urlsplit(PG_URL)._replace(path=f"/{name}"))


@pytest.fixture(scope="session")
def postgres_template():
    """An empty PostgreSQL database with Mealie's schema, built once per version. Tests only ever copy it."""
    import psycopg2

    admin = psycopg2.connect(PG_URL)
    admin.autocommit = True
    built: list[str] = []

    @functools.cache
    def build(version: str) -> str:
        name = f"cookdex_tpl_{version}_{uuid.uuid4().hex[:8]}"
        admin.cursor().execute(f"CREATE DATABASE {name}")
        built.append(name)
        loader = psycopg2.connect(_pg_url(name))
        loader.autocommit = True
        loader.cursor().execute((FIXTURES / f"mealie_v{version}_postgres_schema.sql").read_text(encoding="utf-8"))
        loader.close()  # a database in use can't be copied
        return name

    yield build
    for name in built:
        admin.cursor().execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    admin.close()


@pytest.fixture(params=ENGINES)
def mealie_db(request, tmp_path):
    engine, version = request.param
    if engine == "sqlite":
        path = tmp_path / "mealie.db"
        shutil.copyfile(request.getfixturevalue("sqlite_template")(version), path)
        raw = sqlite3.connect(path)
        db = MealieDB("sqlite", f"sqlite:///{path}", raw, version)
        yield db
        raw.close()
        return

    import psycopg2

    template = request.getfixturevalue("postgres_template")(version)
    name = f"cookdex_it_{uuid.uuid4().hex[:12]}"
    admin = psycopg2.connect(PG_URL)
    admin.autocommit = True
    admin.cursor().execute(f"CREATE DATABASE {name} TEMPLATE {template}")
    url = _pg_url(name)
    raw = psycopg2.connect(url)
    try:
        yield MealieDB("postgres", url, raw, version)
    finally:
        raw.close()
        admin.cursor().execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()


# Deleting recipes (deduplicator fallback) ---------------------------------------


def test_delete_removes_children_and_leaves_other_groups_alone(mealie_db, monkeypatch):
    home, other = mealie_db.group("Home"), mealie_db.group("Neighbours")
    soup = mealie_db.recipe(home, "soup")
    twin = mealie_db.recipe(other, "soup")
    stew = mealie_db.recipe(home, "stew")
    tag = mealie_db.tag(home, "Dinner", "dinner")
    mealie_db.link_tag(soup, tag)
    mealie_db.ingredient(soup, "2 carrots")
    mealie_db.instruction(soup, "Simmer.")
    sub_line = mealie_db.ingredient(stew, "", referenced=soup)

    with mealie_db.client(home, monkeypatch) as db:
        assert db.delete_recipe("soup") is True

    assert mealie_db.slugs(home) == {"stew"}
    assert mealie_db.slugs(other) == {"soup"}
    assert mealie_db.count("recipes_to_tags", "recipe_id", soup) == 0
    assert mealie_db.count("recipes_ingredients", "recipe_id", soup) == 0
    assert mealie_db.count("recipe_instructions", "recipe_id", soup) == 0
    assert mealie_db.count("recipes_ingredients", "recipe_id", twin) == 0  # untouched, had none
    # The stew keeps its line, readable, without the link to the deleted recipe.
    ref, note = mealie_db.sql("SELECT referenced_recipe_id, note FROM recipes_ingredients WHERE id = %s", (sub_line,))[0]
    assert ref is None and note == "Soup"


def test_delete_clears_the_recipe_from_meal_plans(mealie_db, monkeypatch):
    home = mealie_db.group("Home")
    soup = mealie_db.recipe(home, "soup")
    stew = mealie_db.recipe(home, "stew")
    mealie_db.meal_plan(home, soup)
    mealie_db.meal_plan(home, stew)

    with mealie_db.client(home, monkeypatch) as db:
        assert db.delete_recipe("soup") is True

    assert mealie_db.count("group_meal_plans", "recipe_id", soup) == 0
    assert mealie_db.count("group_meal_plans", "recipe_id", stew) == 1


def test_failed_delete_rolls_back_every_step_and_the_connection_recovers(mealie_db, monkeypatch):
    home = mealie_db.group("Home")
    soup = mealie_db.recipe(home, "soup")
    mealie_db.recipe(home, "salad")
    tag = mealie_db.tag(home, "Dinner", "dinner")
    mealie_db.link_tag(soup, tag)
    mealie_db.ingredient(soup, "2 carrots")
    mealie_db.fail_on("DELETE", "OLD.slug = 'soup'")

    with mealie_db.client(home, monkeypatch) as db:
        with pytest.raises(Exception, match="blocked by test"):
            db.delete_recipe("soup")
        # Nothing of the recipe was removed...
        assert mealie_db.slugs(home) == {"soup", "salad"}
        assert mealie_db.count("recipes_to_tags", "recipe_id", soup) == 1
        assert mealie_db.count("recipes_ingredients", "recipe_id", soup) == 1
        # ...and the same connection still works for the next one.
        assert db.delete_recipe("salad") is True
    assert mealie_db.slugs(home) == {"soup"}


def test_deduplicator_database_fallback_from_worker_threads(mealie_db, monkeypatch):
    from cookdex import recipe_deduplicator
    from cookdex.recipe_deduplicator import RecipeDeduplicator

    home = mealie_db.group("Home")
    slugs = [f"dupe-{n}" for n in range(12)]
    for slug in slugs:
        rid = mealie_db.recipe(home, slug)
        mealie_db.ingredient(rid, "salt")
        mealie_db.instruction(rid, "Mix.")

    client = mealie_db.client(home, monkeypatch)
    monkeypatch.setattr(recipe_deduplicator, "resolve_db_client", lambda: client)
    dedup = RecipeDeduplicator(client=None, use_db=True, report_file=Path(os.devnull))
    with ThreadPoolExecutor(max_workers=4) as pool:  # as the deduplicator runs its deletes
        results = list(pool.map(dedup._try_db_delete, slugs))
    client.close()

    assert results == [True] * len(slugs)
    assert mealie_db.slugs(home) == set()


# Yields ---------------------------------------------------------------------------


def test_one_failed_yield_update_keeps_the_others(mealie_db, monkeypatch):
    home = mealie_db.group("Home")
    for slug in ("first", "bad", "last"):
        mealie_db.recipe(home, slug)
    mealie_db.fail_on("UPDATE", "OLD.slug = 'bad'")

    updates = [
        {"slug": "first", "recipe_yield": "4 servings", "recipe_servings": 4.0},
        {"slug": "bad", "recipe_yield": "2 servings"},
        {"slug": "last", "recipe_yield": "6 servings", "recipe_servings": 6.0},
        {"slug": "not-there", "recipe_yield": "1 serving"},
    ]
    with mealie_db.client(home, monkeypatch) as db:
        applied, failed = db.bulk_update_yield(updates, group_id=home)

    assert (applied, failed) == (2, 2)
    rows = dict(mealie_db.sql("SELECT slug, recipe_yield FROM recipes WHERE group_id = %s", (home,)))
    assert rows == {"first": "4 servings", "bad": None, "last": "6 servings"}


def test_database_writes_leave_a_recipes_changed_time_alone(mealie_db, monkeypatch):
    """A recipe kept with "Leave as is" stays kept until its changed time moves (see kept_recipes.own_edit)."""
    home = mealie_db.group("Home")
    recipe = mealie_db.recipe(home, "chili", update_at="2026-12-01 10:00:00")
    changed = "SELECT update_at FROM recipes WHERE slug = 'chili'"
    before = mealie_db.sql(changed)
    with mealie_db.client(home, monkeypatch) as db:
        db.bulk_update_yield([{"recipe_id": recipe, "recipe_servings": 8.0}])
        assert db.link_tag(recipe, db.ensure_tag("Dinner", home, dry_run=False), dry_run=False)
    assert mealie_db.sql(changed) == before and before[0][0]


def test_yield_update_by_api_recipe_id_and_group_scope(mealie_db, monkeypatch):
    home, other = mealie_db.group("Home"), mealie_db.group("Neighbours")
    mine = mealie_db.recipe(home, "chili")
    mealie_db.recipe(other, "chili")
    with mealie_db.client(home, monkeypatch) as db:
        assert db.bulk_update_yield([{"recipe_id": mine, "recipe_servings": 8.0}]) == (1, 0)
        assert db.bulk_update_yield([{"slug": "chili", "recipe_yield": "8 bowls"}], group_id=home) == (1, 0)
    rows = mealie_db.sql("SELECT group_id, recipe_yield, recipe_servings FROM recipes WHERE slug = 'chili'")
    by_group = {mealie_db.native(gid): (yld, servings) for gid, yld, servings in rows}
    assert by_group[home] == ("8 bowls", 8.0)
    assert by_group[other] == (None, 0.0)


# Slugs ------------------------------------------------------------------------------


def test_slug_repair_checks_collisions_per_group_and_takes_api_ids(mealie_db, monkeypatch):
    from cookdex.slug_repair import apply_db_fixes

    home, other = mealie_db.group("Home"), mealie_db.group("Neighbours")
    mealie_db.recipe(other, "pasta")  # same slug in another group: no conflict
    pasta = mealie_db.recipe(home, "pasta-old", "Pasta")
    mealie_db.recipe(home, "pie")
    pie2 = mealie_db.recipe(home, "pie-old", "Pie")  # wants "pie", which is taken here
    monkeypatch.setenv("MEALIE_DB_URL", mealie_db.url)

    mismatches = [
        {"id": pasta, "db_slug": "pasta-old", "expected_slug": "pasta", "name": "Pasta"},
        {"id": pie2, "db_slug": "pie-old", "expected_slug": "pie", "name": "Pie"},
        {"id": str(uuid.uuid4()), "db_slug": "ghost", "expected_slug": "ghost-2", "name": "Ghost"},
    ]
    assert apply_db_fixes(mismatches) == (1, 1, 1)
    assert mealie_db.slugs(home) == {"pasta", "pie", "pie-old"}
    assert mealie_db.slugs(other) == {"pasta"}


def test_reimporter_slug_repair_skips_collisions_and_survives_failures(mealie_db, monkeypatch):
    from cookdex import recipe_reimporter
    from cookdex.recipe_reimporter import RecipeReimporter

    home = mealie_db.group("Home")
    mealie_db.recipe(home, "tacos")
    clash = mealie_db.recipe(home, "tacos-old", "Tacos")
    broken = mealie_db.recipe(home, "nachos-old", "Nachos")
    fine = mealie_db.recipe(home, "salsa-old", "Salsa")
    mealie_db.fail_on("UPDATE", "OLD.slug = 'nachos-old'")

    client = mealie_db.client(home, monkeypatch)
    monkeypatch.setattr(recipe_reimporter, "resolve_db_client", lambda: client)
    reimporter = RecipeReimporter(client=None, report_file=Path(os.devnull))

    assert reimporter._repair_slug("tacos-old", {"id": clash, "name": "Tacos"}) is None
    assert reimporter._repair_slug("nachos-old", {"id": broken, "name": "Nachos"}) is None
    # A failure before must not poison the connection (PostgreSQL aborts it).
    assert reimporter._repair_slug("salsa-old", {"id": fine, "name": "Salsa"}) == "salsa"
    client.close()
    assert mealie_db.slugs(home) == {"tacos", "tacos-old", "nachos-old", "salsa"}


# Tagging ------------------------------------------------------------------------------


def test_tags_match_mealie_slugs_and_links_use_native_ids(mealie_db, monkeypatch):
    home = mealie_db.group("Home")
    dessert = mealie_db.recipe(home, "creme-brulee", "Crème Brûlée")
    existing = mealie_db.tag(home, "Crème Brûlée", "creme-brulee")

    with mealie_db.client(home, monkeypatch) as db:
        # Found by Mealie's slug, not added again as "cr-me-br-l-e".
        assert db.ensure_tag("Crème Brûlée", home, dry_run=False) == existing
        weeknight = db.ensure_tag("Weeknight", home, dry_run=False)
        assert db.ensure_tag("weeknight", home, dry_run=False) == weeknight
        assert db.link_tag(dessert, weeknight, dry_run=False) is True
        assert db.link_tag(dessert, weeknight, dry_run=False) is False  # already linked
        db._db.commit()

    assert mealie_db.sql("SELECT COUNT(*) FROM tags")[0][0] == 2
    linked = mealie_db.sql(
        "SELECT r.slug FROM recipes r JOIN recipes_to_tags rt ON rt.recipe_id = r.id "
        "JOIN tags t ON t.id = rt.tag_id WHERE t.slug = 'weeknight'"
    )
    assert linked == [("creme-brulee",)]


def test_recipe_rows_and_group_lookup_by_api_ids(mealie_db, monkeypatch):
    home, other = mealie_db.group("Home"), mealie_db.group("Neighbours")
    soup = mealie_db.recipe(home, "soup")
    mealie_db.recipe(other, "stew")
    mealie_db.link_tag(soup, mealie_db.tag(home, "Dinner", "dinner"))
    user = uuid.uuid4()
    mealie_db.sql("INSERT INTO users (id, group_id) VALUES (%s, %s)", (mealie_db.native(user), home))

    with mealie_db.client(home, monkeypatch) as db:
        rows = db.get_recipe_rows(group_id=home)
        assert [(row["slug"], row["tag_count"]) for row in rows] == [("soup", 1)]
        assert mealie_db.native(db.get_group_id_for_api_key(str(user))) == home


def test_repair_rewrites_hyphenated_ids_older_cookdex_wrote(mealie_db, monkeypatch):
    home = mealie_db.group("Home")
    soup = mealie_db.recipe(home, "soup")
    # What CookDex 2026.9.1 did on SQLite: dashed ids, which Mealie can't find.
    dashed = str(uuid.uuid4())
    tag_id = dashed if mealie_db.kind == "sqlite" else mealie_db.native(dashed)
    mealie_db.sql("INSERT INTO tags (id, group_id, name, slug) VALUES (%s, %s, %s, %s)", (tag_id, home, "Quick", "quick"))
    mealie_db.sql("INSERT INTO recipes_to_tags (recipe_id, tag_id) VALUES (%s, %s)", (mealie_db.native(soup), tag_id))

    with mealie_db.client(home, monkeypatch) as db:
        expected = 2 if mealie_db.kind == "sqlite" else 0
        assert db.repair_legacy_ids(dry_run=True) == expected
        assert db.repair_legacy_ids(dry_run=False) == expected
        assert db.repair_legacy_ids(dry_run=False) == 0

    linked = mealie_db.sql(
        "SELECT t.id FROM tags t JOIN recipes_to_tags rt ON rt.tag_id = t.id WHERE t.slug = 'quick'"
    )
    assert [str(row[0]) for row in linked] == [mealie_db.native(dashed)]


def test_recipe_rows_read_cook_time_where_the_column_is_gone(mealie_db, monkeypatch):
    # Mealie 3.31 dropped recipes.cook_time (its migration moved the values into
    # perform_time). The scan must still read every recipe, before and after (#196).
    home = mealie_db.group("Home")
    mealie_db.recipe(home, "cooked", perform_time="PT40M")
    has_cook_time = mealie_db.has_column("recipes", "cook_time")
    if has_cook_time:
        mealie_db.recipe(home, "legacy", cook_time="PT20M")

    with mealie_db.client(home, monkeypatch) as db:
        rows = {row["slug"]: row for row in db.get_recipe_rows(group_id=home)}

    assert rows["cooked"]["performTime"] == "PT40M"
    assert "cookTime" in rows["cooked"]
    if has_cook_time:
        assert rows["legacy"]["cookTime"] == "PT20M"
    else:
        assert rows["cooked"]["cookTime"] is None


def test_recipe_rows_read_times_in_either_form(mealie_db, monkeypatch):
    from cookdex.recipe_quality_audit import _has_time

    home = mealie_db.group("Home")
    mealie_db.recipe(home, "old-style", prep_time="PT15M")
    if mealie_db.version != "3_28":
        # 3.29's migration and imports keep parseable times as seconds, text cleared.
        mealie_db.recipe(home, "new-style", total_time_seconds=2700)
    mealie_db.recipe(home, "no-time")

    with mealie_db.client(home, monkeypatch) as db:
        rows = {row["slug"]: row for row in db.get_recipe_rows(group_id=home)}

    assert rows["old-style"]["prepTime"] == "PT15M"
    assert _has_time(rows["old-style"]) and not _has_time(rows["no-time"])
    if mealie_db.version != "3_28":
        assert rows["new-style"]["totalTimeSeconds"] == 2700 and rows["new-style"]["totalTime"] is None
        assert _has_time(rows["new-style"])
    else:
        # Older schemas have no seconds columns; the keys are there, empty.
        assert rows["old-style"]["totalTimeSeconds"] is None
