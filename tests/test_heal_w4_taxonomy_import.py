"""Importing a taxonomy file never blanks a live cookbook, and in-file collisions are reported."""
from cookdex.webui_server import taxonomy_io

from tests.test_taxonomy_io import MemoryProvider


def _plan(document):
    return taxonomy_io.plan_import(MemoryProvider(), taxonomy_io.read_document(document))


def test_an_empty_cookbook_filter_or_description_keeps_the_live_one():
    plan = _plan({"cookbooks": [{"name": "Salads", "queryFilterString": "", "public": False}]})
    assert plan["changes"] == []
    assert plan["summary"]["cookbooks"] == {"new": 0, "updated": 0, "unchanged": 1}


def test_a_new_cookbook_value_still_updates_and_keeps_the_rest():
    plan = _plan({"cookbooks": [{"name": "Salads", "description": "Leafy", "public": False}]})
    [change] = plan["changes"]
    assert change["to"]["description"] == "Leafy"
    assert change["to"]["rule"] == 'tags.name IN ["Salad"]'


def test_names_that_collide_within_one_file_are_reported_not_dropped_silently():
    plan = _plan({"tags": [{"name": "Green"}, {"name": "Greens"}], "labels": [
        {"name": "Mac & Cheese"}, {"name": "mac and cheese"},
    ]})
    assert [c["name"] for c in plan["changes"] if c["kind"] == "tags"] == ["Green"]
    assert any('"Greens"' in note and '"Green"' in note for note in plan["notes"])
    assert any(note.startswith("labels:") and "mac and cheese" in note for note in plan["notes"])


def test_two_file_entries_for_one_cookbook_give_one_change():
    plan = _plan({"cookbooks": [{"name": "Salads", "description": "A"}, {"name": "Salads!", "description": "B"}]})
    assert len(plan["changes"]) == 1
    assert plan["notes"]
