"""Leave as is: recipes a cleanup flagged that someone chose to keep as they are."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cookdex import kept_recipes
from tests.webapp import CSRF as _CSRF
from tests.webapp import login as _login
from tests.webapp import make_app as _make_app
from tests.fakes import FakeMealie


def test_a_kept_recipe_stays_kept_until_it_changes():
    kept = kept_recipes.load({kept_recipes.ENV_KEY: json.dumps({"pancakes": "2026-11-01T10:00:00", "waffles": ""})})
    assert kept_recipes.is_kept({"slug": "pancakes", "updatedAt": "2026-11-01T10:00:00"}, kept)
    assert not kept_recipes.is_kept({"slug": "pancakes", "updatedAt": "2026-11-20T09:00:00"}, kept)
    assert kept_recipes.is_kept({"slug": "waffles", "updatedAt": "2026-11-20T09:00:00"}, kept)
    assert not kept_recipes.is_kept({"slug": "toast"}, kept)


def test_stamps_compare_as_instants():
    """#253: Mealie writes one UTC time as ``+00:00`` or ``Z`` depending on the endpoint."""
    from cookdex.recipe_text_cache import normalize_stamp
    from cookdex.webui_server.kept import covers

    same = ["2026-11-01T19:42:52.757448+00:00", "2026-11-01T19:42:52.757448Z", "2026-11-01T19:42:52.757448"]
    assert len({normalize_stamp(s) for s in same}) == 1
    assert normalize_stamp("2026-11-01T21:42:52.757448+02:00") == normalize_stamp(same[0])
    assert normalize_stamp("t1") == "t1" and normalize_stamp(None) == ""
    # A stamp stored by an earlier version, as Mealie wrote it, still matches once loaded.
    kept = kept_recipes.load({kept_recipes.ENV_KEY: json.dumps({"pancakes": same[1]})})
    assert kept_recipes.is_kept({"slug": "pancakes", "updatedAt": same[0]}, kept)
    entry = {"pancakes": {"updated_at": normalize_stamp(same[1])}}
    assert covers({"slug": "pancakes", "updated_at": normalize_stamp(same[0])}, entry)
    assert not covers({"slug": "pancakes", "updated_at": normalize_stamp("2026-11-02T00:00:00Z")}, entry)


def test_load_reads_the_job_environment(tmp_path):
    env = {kept_recipes.ENV_KEY: json.dumps({"a": "x"})}
    assert kept_recipes.load(env) == {"a": "x"}
    # The web UI passes a file, since a long list overflows an env variable.
    path = tmp_path / "kept.json"
    path.write_text(json.dumps({f"recipe-{n}": "2026-11-20T10:00:00" for n in range(5000)}), encoding="utf-8")
    assert len(kept_recipes.load({kept_recipes.PATH_ENV_KEY: str(path)})) == 5000
    assert kept_recipes.load({kept_recipes.PATH_ENV_KEY: str(tmp_path / "gone.json")}) == {}
    assert kept_recipes.load({kept_recipes.ENV_KEY: "not json"}) == {}
    assert kept_recipes.load({}) == {}


def test_junk_filter_leaves_kept_recipes_alone(tmp_path, monkeypatch):
    from cookdex.recipe_junk_filter import RecipeJunkFilter

    recipes = [
        {"slug": "forked-uat-batch-1", "name": "Forked UAT Batch 1", "updatedAt": "t1", "recipeIngredient": [], "recipeInstructions": []},
        {"slug": "about-us", "name": "About Us", "updatedAt": "t1", "recipeIngredient": [], "recipeInstructions": []},
    ]
    client = FakeMealie(recipes)
    monkeypatch.setenv(kept_recipes.ENV_KEY, json.dumps({"forked-uat-batch-1": "t1"}))
    report = RecipeJunkFilter(client, apply=False, dry_run=True, report_file=tmp_path / "r.json").run()
    assert [a["slug"] for a in report["actions"]] == ["about-us"]
    assert report["actions"][0]["updated_at"] == "t1"


def test_name_normalizer_leaves_kept_recipes_alone(tmp_path, monkeypatch):
    from cookdex.recipe_name_normalizer import RecipeNameNormalizer

    client = FakeMealie([
        {"slug": "plum-jam-recipe", "name": "plum jam recipe (no peel)", "updatedAt": "t1"},
        {"slug": "hummus-recipe", "name": "hummus recipe", "updatedAt": "t2"},
    ])
    monkeypatch.setenv(kept_recipes.ENV_KEY, json.dumps({"plum-jam-recipe": "t1"}))
    report = RecipeNameNormalizer(client, dry_run=True, apply=False, report_file=tmp_path / "n.json").run()
    slugs = [a["slug"] for a in report["actions"]]
    assert "plum-jam-recipe" not in slugs and "hummus-recipe" in slugs


def _library_app(tmp_path, monkeypatch):
    app, services_holder = _make_app(tmp_path, monkeypatch)
    return app


def _preview_with(state, items):
    state.create_run("p1", "clean-recipes", {"dry_run": True}, "admin", None, "p1.log")
    state.update_run_status("p1", status="succeeded", finished_at="2026-11-24T10:00:00Z")
    state.set_run_results("p1", [{"source": "x", "kind": "recipe_delete", "items": items}])


def test_library_hides_kept_recipes_until_they_change(tmp_path, monkeypatch):
    app = _library_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        _login(client)
        state = app.state.services.state
        item = {"slug": "forked-uat-batch-1", "name": "Forked UAT Batch 1", "group": "junk", "status": "planned", "updated_at": "t1"}
        _preview_with(state, [item])
        ids = lambda: [f["id"] for f in client.get("/cookdex/api/v1/library").json()["findings"]]
        assert "not-recipes" in ids()

        kept = client.post("/cookdex/api/v1/library/kept", headers=_CSRF,
                           json={"items": [{"slug": item["slug"], "name": item["name"], "kind": "junk", "updated_at": "t1"}]})
        assert kept.json() == {"kept": 1}
        body = client.get("/cookdex/api/v1/library").json()
        assert "not-recipes" not in [f["id"] for f in body["findings"]]
        assert body["kept"] == {"forked-uat-batch-1": "t1"}
        listed = client.get("/cookdex/api/v1/library/kept").json()["items"]
        assert listed[0]["slug"] == "forked-uat-batch-1" and listed[0]["by"] == "admin"

        # CookDex tagged it after that scan: the older scan doesn't flag it again.
        from cookdex.webui_server import kept as kept_store

        kept_store.tidy(state, [{"slug": item["slug"], "was": "t1", "updated_at": "t2"}])
        assert "not-recipes" not in ids()
        kept_store.keep(state, [{"slug": item["slug"], "name": item["name"], "kind": "junk", "updated_at": "t1"}], "admin")

        # Changed in Mealie since: flagged again.
        state.set_run_results("p1", [{"source": "x", "kind": "recipe_delete", "items": [{**item, "updated_at": "t2"}]}])
        assert "not-recipes" in ids()

        forgot = client.post("/cookdex/api/v1/library/kept/forget", headers=_CSRF, json={"slugs": ["forked-uat-batch-1"]})
        assert forgot.json() == {"forgotten": 1}
        assert client.get("/cookdex/api/v1/library").json()["kept"] == {}


def _state(tmp_path):
    from cookdex.webui_server.state import StateStore

    state = StateStore(tmp_path / "state.db")
    state.initialize([])
    return state


def test_jobs_get_the_kept_list(tmp_path):
    from cookdex.webui_server import kept

    state = _state(tmp_path)
    kept.keep(state, [{"slug": "a", "name": "A", "kind": "junk", "updated_at": "t1"}], "admin")
    assert kept.job_env(state) == {"a": "t1"}


def _reported(tmp_path, monkeypatch, kept, recipes):
    """What a job that read *recipes* reports for this kept list."""
    from cookdex.reporting import RESULT_PATH_ENV, read_results

    path = tmp_path / "tidy.jsonl"
    path.unlink(missing_ok=True)
    monkeypatch.setenv(RESULT_PATH_ENV, str(path))
    monkeypatch.setenv(kept_recipes.ENV_KEY, json.dumps(kept))
    assert kept_recipes.load_and_tidy(recipes) == kept
    return [item for entry in read_results(path) for item in entry["items"]]


def test_a_job_reports_kept_recipes_that_are_gone_or_have_no_stamp(tmp_path, monkeypatch):
    recipes = [{"slug": "soup", "updatedAt": "t2"}, {"slug": "stew", "updatedAt": "t2"}, {"slug": "toast", "updatedAt": "t2"}]
    assert _reported(tmp_path, monkeypatch, {"soup": "t1", "stew": "", "cake": "t1"}, recipes) == [
        {"slug": "stew", "updated_at": "t2"}, {"slug": "cake", "gone": True},
    ]
    assert _reported(tmp_path, monkeypatch, {"soup": "t1"}, recipes) == []
    # None of them there: another Mealie, or an empty answer, not a clear-out.
    assert _reported(tmp_path, monkeypatch, {"cake": "t1", "pie": ""}, recipes) == []
    assert _reported(tmp_path, monkeypatch, {"soup": "t1"}, []) == []


def test_tidying_changes_only_what_was_reported(tmp_path):
    from cookdex.webui_server import kept

    state = _state(tmp_path)
    kept.keep(state, [{"slug": "soup", "updated_at": "t1"}, {"slug": "stew"}, {"slug": "cake", "updated_at": "t1"}], "admin")
    kept.tidy(state, [
        {"slug": "stew", "updated_at": "t2"}, {"slug": "cake", "gone": True},
        {"slug": "soup", "updated_at": "t9"},  # kept again, with a stamp, while the job ran
        {"slug": "pie", "updated_at": "t2"},  # forgotten while the job ran
    ])
    assert kept.job_env(state) == {"soup": "t1", "stew": "t2"}
    assert kept.all_kept(state)["stew"]["by"] == "admin"


@pytest.mark.parametrize("broken", [False, True])
def test_a_finished_run_tidies_the_list_and_hides_the_report(tmp_path, monkeypatch, broken):
    from cookdex.webui_server import kept
    from cookdex.webui_server.runner import RunQueueManager

    state = _state(tmp_path)
    kept.keep(state, [{"slug": "soup", "updated_at": "t1"}, {"slug": "cake", "updated_at": "t1"}], "admin")
    state.create_run("r1", "clean-recipes", {"dry_run": True}, "admin", None, "r1.log")
    entries = [
        {"source": "x", "kind": kept_recipes.TIDY_KIND, "items": [{"slug": "cake", "gone": True}]},
        {"source": "x", "summary": {"Total": 1}},
    ]
    (tmp_path / "r1.result.jsonl").write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
    if broken:  # the run's own results still count
        monkeypatch.setattr(kept, "tidy", lambda *_: 1 / 0)
    runner = RunQueueManager(state, None, dict, tmp_path)
    assert runner.ingest_results("r1") == state.get_run_results("r1") == [entries[1]]
    assert set(kept.all_kept(state)) == ({"soup", "cake"} if broken else {"soup"})


def test_a_reviewed_rename_skips_a_recipe_left_as_is_since(tmp_path, monkeypatch):
    from cookdex.recipe_name_normalizer import RecipeNameNormalizer

    client = FakeMealie([{"slug": "plum-jam-recipe", "name": "plum jam recipe", "updatedAt": "t1"}])
    renamed = []
    client.patch_recipe = lambda slug, payload: renamed.append(slug) or {}
    monkeypatch.setattr("cookdex.recipe_name_normalizer.load_apply_plan",
                        lambda kind: {"rename": {"plum-jam-recipe": {"from": "plum jam recipe", "to": "Plum Jam"}}})
    monkeypatch.setenv(kept_recipes.ENV_KEY, json.dumps({"plum-jam-recipe": "t1"}))
    RecipeNameNormalizer(client, dry_run=False, apply=True, report_file=tmp_path / "n.json").run()
    assert renamed == []


def test_duplicates_leave_a_kept_recipe_alone(tmp_path, monkeypatch):
    from cookdex.deleted_recipes import RecipeArchive
    from cookdex.recipe_deduplicator import RecipeDeduplicator
    from tests.test_deleted_recipes import _dupe_mealie

    mealie = _dupe_mealie()
    slugs = sorted(mealie.recipes)
    monkeypatch.setenv(kept_recipes.ENV_KEY, json.dumps({slug: "" for slug in slugs}))
    archive = RecipeArchive(tmp_path / "copies", mealie)
    report = RecipeDeduplicator(mealie, dry_run=False, apply=True, report_file=tmp_path / "d.json", archive=archive).run()
    assert sorted(mealie.recipes) == slugs
    assert report["summary"]["deleted"] == 0


@pytest.mark.parametrize("action", ["keep", "forget"])
def test_two_clicks_at_once_both_count(tmp_path, monkeypatch, action):
    """#225: both read the same list, so the second save undid the first."""
    from threading import Barrier, BrokenBarrierError, Thread

    from cookdex.webui_server import kept

    state = _state(tmp_path)
    slugs = ("pancakes", "waffles")
    if action == "keep":
        expected = set(slugs)

        def click(slug):
            kept.keep(state, [{"slug": slug}], "admin")
    else:
        expected = set()
        kept.keep(state, [{"slug": slug} for slug in slugs], "admin")

        def click(slug):
            kept.forget(state, [slug])

    both_read = Barrier(2)
    read = kept.all_kept

    def slow_read(store):
        current = read(store)
        try:
            both_read.wait(timeout=0.3)  # unlocked, both threads get here with the same list
        except BrokenBarrierError:
            pass
        return current

    monkeypatch.setattr(kept, "all_kept", slow_read)
    threads = [Thread(target=click, args=(slug,)) for slug in slugs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(read(state)) == expected


class _StampingMealie(FakeMealie):
    """Moves updatedAt on every save, as Mealie does."""

    saves = 0

    def patch_recipe(self, slug, payload):
        self.saves += 1
        recipe = self.recipes[slug]
        recipe.update(payload, updatedAt=f"saved-{self.saves}")
        return dict(recipe)


@pytest.fixture
def kept_run(tmp_path, monkeypatch):
    """Start a run with a kept list; returns the state, and what applying the run's report leaves."""
    from cookdex.reporting import RESULT_PATH_ENV, read_results
    from cookdex.webui_server import kept

    state = _state(tmp_path)
    listed, results = tmp_path / "run.kept.json", tmp_path / "run.jsonl"

    def start(entries):
        kept.keep(state, [{"slug": slug, "updated_at": at} for slug, at in entries.items()], "admin")
        listed.write_text(json.dumps(kept.job_env(state)), encoding="utf-8")
        monkeypatch.setenv(kept_recipes.PATH_ENV_KEY, str(listed))
        monkeypatch.setenv(RESULT_PATH_ENV, str(results))
        monkeypatch.setattr(kept_recipes, "_live", None)  # a run is its own process

    def finish():
        kept.tidy(state, [item for entry in read_results(results) for item in entry["items"]])
        return kept.job_env(state)

    return state, start, finish


def test_a_jobs_own_edits_dont_put_a_kept_recipe_up_for_review(kept_run):
    _state_, start, finish = kept_run
    client = _StampingMealie([{"slug": slug, "updatedAt": at} for slug, at in
                              {"soup": "t1", "stew": "t2", "cake": "t2", "toast": "t1"}.items()])
    start({"soup": "t1", "stew": "t1", "cake": ""})  # someone edited the stew since it was kept
    for slug in ("soup", "stew", "cake", "toast", "soup"):
        assert kept_recipes.patch_recipe(client, slug, {"tags": []})["slug"] == slug
    now = {"soup": "saved-5", "stew": "t1", "cake": "saved-3"}
    assert kept_recipes.load() == now  # what the run's next stage reads
    assert kept_recipes.is_kept(client.recipes["soup"], now) and not kept_recipes.is_kept(client.recipes["stew"], now)
    assert finish() == now


def test_a_choice_made_while_the_job_ran_wins(kept_run):
    from cookdex.webui_server import kept

    state, start, finish = kept_run
    client = _StampingMealie([{"slug": slug, "updatedAt": "t1"} for slug in ("soup", "stew")])
    start({"soup": "t1", "stew": "t1"})
    for slug in ("soup", "stew"):
        kept_recipes.patch_recipe(client, slug, {"tags": []})
    kept.keep(state, [{"slug": "soup", "updated_at": "t5"}], "admin")
    kept.forget(state, ["stew"])
    assert finish() == {"soup": "t5"}


def test_a_failed_save_or_an_unreadable_answer_leaves_the_list_alone(kept_run):
    import requests

    _state_, start, finish = kept_run
    client = _StampingMealie([{"slug": "soup", "updatedAt": "t1"}])
    start({"soup": "t1"})

    def fail():
        raise requests.ConnectionError("gone")

    with pytest.raises(requests.ConnectionError):
        kept_recipes.own_edit(client, "soup", fail)
    assert kept_recipes.own_edit(client, "soup", lambda: "answer", json.loads) == "answer"
    assert finish() == {"soup": "t1"}


def _yields(client):
    from cookdex.yield_normalizer import YieldAction, YieldNormalizer

    action = YieldAction("soup", "Soup", "set_text", "4 servings", 4.0, {"recipeYield": "4 servings"})
    YieldNormalizer(client, dry_run=False, apply=True)._apply_concurrent([action])


def _tags(client):
    from cookdex.rule_tagger import RecipeRuleTagger

    additions = {"soup": {"tags": [{"id": "1", "name": "Dinner", "slug": "dinner"}]}}
    RecipeRuleTagger.__new__(RecipeRuleTagger)._api_save(client, {"soup": client.get_recipe("soup")}, additions)


def _ai_categories(client):
    from cookdex.categorizer_core import MealieCategorizer
    from tests.fakes import FakeResponse

    client.request = lambda _method, _path, json, timeout: FakeResponse(200, client.patch_recipe("soup", json))
    categorizer = MealieCategorizer.__new__(MealieCategorizer)
    categorizer.client = client
    assert categorizer._patch_recipe("soup", {"tags": []}).status_code == 200


def _review_tag(client):
    from cookdex.ingredient_parser import ReviewTagManager

    manager = ReviewTagManager(client, "Needs Review", dry_run=False)
    manager._tag, manager._resolved = {"id": "1", "name": "Needs Review", "slug": "needs-review"}, True
    assert manager.ensure_tagged("soup", [])


@pytest.mark.parametrize("job", [_yields, _tags, _ai_categories, _review_tag])
def test_each_job_that_adds_details_leaves_a_kept_recipe_kept(kept_run, monkeypatch, job):
    _state_, start, finish = kept_run
    monkeypatch.setattr("cookdex.rule_tagger.remember_recipe_texts", lambda _fulls: None)
    client = _StampingMealie([{"slug": "soup", "updatedAt": "t1"}])
    start({"soup": "t1"})
    job(client)
    assert client.saves == 1 and finish() == {"soup": "saved-1"}
