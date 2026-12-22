"""Cookbook filters follow each merge, even when a run stops or a merge 'fails'."""
from __future__ import annotations

import json

import pytest
import requests

from cookdex import organize_apply
from cookdex.taxonomy_duplicates import TaxonomyDuplicatesManager


@pytest.fixture(autouse=True)
def _checkpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path / "checkpoints"))


class Stopped(BaseException):
    """The job being stopped (like a kill), not an error the code handles."""


class LiveMealie:
    """Tags and cookbooks that change the way Mealie's do: a merge deletes the source."""

    def __init__(self, tags, cookbooks):
        self.items = {"tags": [dict(t) for t in tags], "categories": []}
        self.cookbooks = [dict(c) for c in cookbooks]
        self.merges: list[tuple[str, str]] = []
        self.stop_before_cookbooks = False
        self.answer_merge_with: Exception | None = None
        self.merge_really_fails = False

    def get_organizer_items(self, kind, per_page=1000):
        return [dict(i) for i in self.items[kind]]

    def merge_organizer_item(self, kind, source, target):
        if self.merge_really_fails:
            raise requests.HTTPError("merge failed (500)")
        self.merges.append((source, target))
        self.items[kind] = [i for i in self.items[kind] if i["id"] != source]
        if self.answer_merge_with is not None:
            raise self.answer_merge_with

    def list_cookbooks(self, per_page=1000):
        if self.stop_before_cookbooks:
            raise Stopped()
        return [dict(c) for c in self.cookbooks]

    def get_cookbook(self, cookbook_id):
        return dict(next(c for c in self.list_cookbooks() if str(c["id"]) == cookbook_id))

    def update_cookbook(self, cookbook):
        self.cookbooks = [cookbook if c["id"] == cookbook["id"] else c for c in self.cookbooks]
        return cookbook


def _tag(tag_id, name, count):
    return {"id": tag_id, "name": name, "groupId": "g", "recipeCount": count}


TAGS = [_tag("t1", "Pie", 5), _tag("t2", "Pies", 1), _tag("s1", "Soup", 4), _tag("s2", "Soups", 2)]
COOKBOOKS = [{"id": "cb", "name": "Bakes", "queryFilterString": 'tags.id IN ["t2","s2"]'}]


def _run(client, tmp_path, *, apply=True):
    return TaxonomyDuplicatesManager(client, kinds=["tags"], apply=apply, report_file=tmp_path / "r.json").run()


def test_each_merge_repoints_cookbooks_before_the_next(tmp_path):
    client = LiveMealie(TAGS, COOKBOOKS)
    seen: list[str] = []
    real_merge = client.merge_organizer_item

    def merge_and_look(kind, source, target):
        seen.append(client.cookbooks[0]["queryFilterString"])
        real_merge(kind, source, target)

    client.merge_organizer_item = merge_and_look
    _run(client, tmp_path)
    # The second merge already sees the first one's repoint.
    assert seen[1] == 'tags.id IN ["t1","s2"]'
    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["t1","s1"]'


def test_a_stop_between_merge_and_repoint_is_finished_next_run(tmp_path):
    client = LiveMealie(TAGS, COOKBOOKS)
    client.stop_before_cookbooks = True
    with pytest.raises(Stopped):
        _run(client, tmp_path)
    assert len(client.merges) == 1  # merged, but the run stopped before repointing
    stopped_source = client.merges[0][0]
    assert stopped_source in client.cookbooks[0]["queryFilterString"]

    client.stop_before_cookbooks = False
    report = _run(client, tmp_path)

    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["t1","s1"]'
    assert report["summary"]["cookbook_missing_references"] == 0
    assert not (tmp_path / "checkpoints" / "cookbook_repoints_pending.json").exists()


def test_a_merge_reported_failed_that_went_through_is_treated_as_merged(tmp_path):
    client = LiveMealie(TAGS[:2], [{"id": "cb", "name": "Pies", "queryFilterString": 'tags.id IN ["t2"]'}])
    client.answer_merge_with = requests.HTTPError("POST /organizers/tags/merge failed (504)")
    report = _run(client, tmp_path)
    assert report["summary"]["actions_applied"] == 1
    assert report["summary"]["actions_failed"] == 0
    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["t1"]'


def test_a_merge_that_really_failed_leaves_cookbooks_alone(tmp_path):
    client = LiveMealie(TAGS[:2], [{"id": "cb", "name": "Pies", "queryFilterString": 'tags.id IN ["t2"]'}])
    client.merge_really_fails = True
    report = _run(client, tmp_path)
    assert report["summary"]["actions_failed"] == 1
    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["t2"]'
    assert not (tmp_path / "checkpoints" / "cookbook_repoints_pending.json").exists()


def test_filters_on_ids_that_no_longer_exist_are_reported(tmp_path, capsys):
    client = LiveMealie([_tag("t1", "Pie", 5)], [{"id": "cb", "name": "Old", "queryFilterString": 'tags.id IN ["gone"]'}])
    report = _run(client, tmp_path, apply=False)
    assert report["cookbook_missing_references"] == ["Cookbook 'Old' filters on a tag that no longer exists (gone)."]
    summary = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[summary] ")][-1]
    assert json.loads(summary.removeprefix("[summary] "))["Cookbook Filters On Missing Items"] == 1


# ── Organize ──────────────────────────────────────────────────────────


class OrganizeMealie(LiveMealie):
    def __init__(self, tags, cookbooks):
        super().__init__(tags, cookbooks)
        self.items["tools"] = []
        self.renames: list[tuple[str, str]] = []

    def get_organizer_items(self, kind, per_page=1000):
        return super().get_organizer_items(kind)

    def rename_organizer_item(self, kind, item_id, name):
        self.renames.append((item_id, name))
        for item in self.items[kind]:
            if item["id"] == item_id:
                item["name"] = name

    def list_cookbooks(self, per_page=1000):
        return super().list_cookbooks()


def _organize(monkeypatch, tmp_path, client, changes):
    monkeypatch.setenv("COOKDEX_APPLY_PLAN", json.dumps({"organize": {"changes": changes}}))
    monkeypatch.setenv("COOKDEX_RESULT_PATH", str(tmp_path / "results.jsonl"))
    return organize_apply.run(client, dry_run=False)


def test_organize_merge_then_rename_onto_the_freed_name(monkeypatch, tmp_path):
    client = OrganizeMealie(
        [_tag("a", "Salad", 3), _tag("b", "Greens", 2), _tag("c", "salads", 1)],
        [{"id": "cb", "name": "Green things", "queryFilterString": 'tags.id IN ["a"]'}],
    )
    result = _organize(monkeypatch, tmp_path, client, [
        {"op": "rename", "kind": "tags", "id": "c", "name": "salads", "to": "Salad"},
        {"op": "merge", "kind": "tags", "id": "a", "name": "Salad", "target_id": "b", "target_name": "Greens"},
    ])
    assert result["applied"] == 2
    assert client.renames == [("c", "Salad")]
    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["b"]'


def test_organize_finishes_a_repoint_a_stopped_run_left(monkeypatch, tmp_path):
    client = OrganizeMealie([_tag("a", "Salad", 3), _tag("b", "Greens", 2)],
                            [{"id": "cb", "name": "Greens", "queryFilterString": 'tags.id IN ["a"]'}])
    merge = {"op": "merge", "kind": "tags", "id": "a", "name": "Salad", "target_id": "b", "target_name": "Greens"}
    client.stop_before_cookbooks = True
    with pytest.raises(Stopped):
        _organize(monkeypatch, tmp_path, client, [merge])
    assert client.merges == [("a", "b")]

    client.stop_before_cookbooks = False
    result = _organize(monkeypatch, tmp_path, client, [])
    assert client.cookbooks[0]["queryFilterString"] == 'tags.id IN ["b"]'
    assert result["cookbooks_failed"] == 0


def test_organize_label_merge_repoints_food_label_filters(monkeypatch, tmp_path):
    from cookdex.providers import MealieProvider

    from tests.test_organize import FakeLabelMealie

    client = FakeLabelMealie()
    client.list_cookbooks = lambda: [
        {"id": "cb", "name": "Veg", "queryFilterString": 'recipe_ingredient.food.label_id IN ["l2"]'}
    ]
    monkeypatch.setenv("COOKDEX_APPLY_PLAN", json.dumps({"organize": {"changes": [
        {"op": "merge", "kind": "labels", "id": "l2", "name": "produce", "target_id": "l1", "target_name": "Produce"},
    ]}}))
    monkeypatch.setenv("COOKDEX_RESULT_PATH", str(tmp_path / "results.jsonl"))

    result = organize_apply.run(client, dry_run=False, provider=MealieProvider(client))

    assert result["applied"] == 1
    assert ("cookbook", 'recipe_ingredient.food.label_id IN ["l1"]') in client.calls


def test_a_repoint_starts_from_the_cookbook_as_it_is_now(tmp_path):
    """R5: the whole cookbook from the start-of-run listing was PUT, undoing edits made since."""
    from cookdex.taxonomy_duplicates import CookbookRepointer

    client = LiveMealie(TAGS, COOKBOOKS)
    repointer = CookbookRepointer(client, pending_file=tmp_path / "pending.json")
    repointer._load_cookbooks()  # the run's listing
    client.cookbooks = [{**client.cookbooks[0], "name": "Bakes and pies", "public": True}]  # edited in Mealie since

    assert repointer.repoint_cookbooks({"t2": "t1"}, executable=True)["repointed"] == 1
    [saved] = client.cookbooks
    assert saved["name"] == "Bakes and pies" and saved["public"] is True
    assert saved["queryFilterString"] == 'tags.id IN ["t1","s2"]'


@pytest.mark.parametrize("locks", [True, False], ids=["locks", "no locks, as on Windows"])
def test_two_runs_keep_each_others_pending_notes(tmp_path, monkeypatch, locks):
    """#241: each run saved its own copy of the notes, dropping what the other had added."""
    from cookdex.taxonomy_duplicates import CookbookRepointer

    if not locks:
        monkeypatch.setattr("cookdex.atomic_write.fcntl", None)
    path = tmp_path / "checkpoints" / "pending.json"  # a new install has no such folder yet
    first, second = (CookbookRepointer(LiveMealie(TAGS, COOKBOOKS), pending_file=path) for _ in range(2))
    assert first.pending == second.pending == {}  # both runs have started

    first._note("t2", {"kind": "tags", "target_id": "t1"})
    second._note("f2", {"kind": "foods", "target_id": "f1"})
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"t2", "f2"}
    second._drop_notes(["f2"])
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"t2"}
    first._drop_notes(["t2"])
    assert not path.exists()


def test_two_runs_saving_a_note_at_once_both_keep_theirs(tmp_path, monkeypatch):
    from threading import Barrier, BrokenBarrierError, Thread

    from cookdex import atomic_write
    from cookdex.taxonomy_duplicates import CookbookRepointer

    if atomic_write.fcntl is None:
        pytest.skip("Windows has no lock")
    path = tmp_path / "pending.json"
    both_read = Barrier(2)
    read = CookbookRepointer._read_pending

    def slow_read(self):
        notes = read(self)
        try:
            both_read.wait(timeout=0.3)  # unlocked, both runs get here with the same notes
        except BrokenBarrierError:
            pass
        return notes

    runs = [CookbookRepointer(LiveMealie(TAGS, COOKBOOKS), pending_file=path) for _ in range(2)]
    assert [run.pending for run in runs] == [{}, {}]
    monkeypatch.setattr(CookbookRepointer, "_read_pending", slow_read)
    threads = [Thread(target=run._note, args=(name, {"kind": "tags", "target_id": "t1"})) for run, name in zip(runs, ("a", "b"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"a", "b"}
