"""A narrower preview doesn't hide the Library's other findings."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.webapp import login as _login
from tests.webapp import finished_run as _finished_run
from tests.webapp import make_app as _make_app

_FULL_PREVIEW = [
    {"source": "j", "kind": "recipe_delete", "items": [
        {"slug": "privacy", "name": "Privacy Policy", "group": "junk", "status": "planned"},
        {"slug": "chili-1", "name": "Chili", "group": "duplicate", "status": "planned"},
    ]},
    {"source": "n", "kind": "recipe_rename", "items": [
        {"slug": "a-b", "old_name": "a-b", "new_name": "A B", "status": "planned"},
    ]},
]
_TAXONOMY = [{"source": "t", "summary": {"__title__": "Tag & Category Duplicates",
                                        "Tags Merge Candidates": 2, "Categories Merge Candidates": 1}}]


def _library(tmp_path: Path, monkeypatch, runs):
    app, _ = _make_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        state = app.state.services.state
        _finished_run(state, "h1", "health-check", {}, [], tmp_path)
        for run_id, task_id, options, results in runs:
            _finished_run(state, run_id, task_id, options, results, tmp_path)
        _login(client)
        library = client.get("/cookdex/api/v1/library").json()
    return {f["id"]: f for f in library["findings"]}


def test_a_names_only_preview_keeps_the_junk_and_duplicate_findings(tmp_path: Path, monkeypatch):
    findings = _library(tmp_path, monkeypatch, [
        ("c1", "clean-recipes", {"dry_run": True}, _FULL_PREVIEW),
        ("c2", "clean-recipes", {"dry_run": True, "run_dedup": False, "run_junk": False}, [
            {"source": "n", "kind": "recipe_rename", "items": [
                {"slug": "x-y", "old_name": "x-y", "new_name": "X Y", "status": "planned"},
            ]},
        ]),
    ])
    assert findings["not-recipes"]["action"]["run_id"] == "c1"
    assert findings["duplicates"]["action"]["run_id"] == "c1"
    assert findings["names"]["examples"] == ["x-y → X Y"]
    assert findings["names"]["action"]["run_id"] == "c2"


def test_a_live_names_cleanup_only_drops_the_names_finding(tmp_path: Path, monkeypatch):
    findings = _library(tmp_path, monkeypatch, [
        ("c1", "clean-recipes", {"dry_run": True}, _FULL_PREVIEW),
        ("c2", "clean-recipes", {"dry_run": False, "run_dedup": False, "run_junk": False}, []),
    ])
    assert "names" not in findings
    assert findings["not-recipes"]["count"] == 1


def test_a_foods_and_units_preview_keeps_the_tag_duplicates(tmp_path: Path, monkeypatch):
    findings = _library(tmp_path, monkeypatch, [
        ("t1", "cleanup-duplicates", {"dry_run": True, "target": "taxonomy"}, _TAXONOMY),
        ("t2", "cleanup-duplicates", {"dry_run": True, "target": "both"}, []),
    ])
    assert findings["taxonomy-duplicates"]["count"] == 3
