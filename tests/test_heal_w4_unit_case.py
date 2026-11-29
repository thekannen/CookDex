"""Short unit spellings keep their case: T is a tablespoon, t a teaspoon."""
import json

from cookdex.merge_checkpoint import MergeCheckpointMixin
from cookdex.units_manager import UnitsCleanupManager

from tests.test_units_manager import FakeUnitsClient


def _run(tmp_path, units, *, alias_file=""):
    client = FakeUnitsClient(units=units)
    manager = UnitsCleanupManager(
        client,
        apply=True,
        alias_file=alias_file,
        report_file=tmp_path / "report.json",
        checkpoint_dir=tmp_path / "cp",
    )
    return client, manager.run()


def test_case_only_short_units_are_never_merged(tmp_path):
    units = [
        {"id": "u1", "name": "T"}, {"id": "u2", "name": "t"},
        {"id": "u3", "name": "C"}, {"id": "u4", "name": "c"},
    ]
    client, report = _run(tmp_path, units)
    assert client.merges == []
    assert report["summary"]["merge_candidates_total"] == 0


def test_longer_case_variants_still_merge(tmp_path):
    client, _report = _run(tmp_path, [{"id": "u1", "name": "Cup"}, {"id": "u2", "name": "cup"}])
    assert client.merges == [("u2", "u1")]


def test_short_abbreviations_match_exactly_in_alias_folding(tmp_path):
    units = [
        {"id": "tb", "name": "tablespoon", "abbreviation": "T"},
        {"id": "ts", "name": "teaspoon", "abbreviation": "t"},
        {"id": "x1", "name": "T"},
        {"id": "x2", "name": "t"},
    ]
    client, _report = _run(tmp_path, units)
    assert sorted(client.merges) == [("x1", "tb"), ("x2", "ts")]


def test_alias_file_short_aliases_match_exactly(tmp_path):
    alias_file = tmp_path / "aliases.json"
    alias_file.write_text(json.dumps([{"name": "teaspoon", "aliases": ["t"]}]), encoding="utf-8")
    client, _report = _run(tmp_path, [{"id": "a", "name": "teaspoon"}, {"id": "b", "name": "T"}], alias_file=alias_file)
    assert client.merges == []


def test_normalize_name_folds_case_width_and_spaces():
    assert MergeCheckpointMixin.normalize_name("  Ｃｕｐ   Of\tTea ") == "cup of tea"
    assert MergeCheckpointMixin.normalize_name(None) == ""
    assert UnitsCleanupManager.normalize_name("T") == "T"
    assert UnitsCleanupManager.normalize_name(" mL ") == "mL"
    assert UnitsCleanupManager.normalize_name("Tbsp") == "tbsp"


class _Checkpointed(MergeCheckpointMixin):
    def __init__(self, directory):
        self.checkpoint_dir = directory
        self.checkpoint_path = directory / "cp.json"


def test_checkpoint_round_trip(tmp_path):
    holder = _Checkpointed(tmp_path / "nested")
    assert holder.load_checkpoint() == set()
    holder.save_checkpoint({"b", "a"})
    assert json.loads(holder.checkpoint_path.read_text())["merged_source_ids"] == ["a", "b"]
    assert holder.load_checkpoint() == {"a", "b"}


def test_checkpoint_ignores_damaged_files(tmp_path):
    holder = _Checkpointed(tmp_path)
    holder.checkpoint_path.write_text("{not json", encoding="utf-8")
    assert holder.load_checkpoint() == set()
    holder.checkpoint_path.write_text(json.dumps({"merged_source_ids": "x"}), encoding="utf-8")
    assert holder.load_checkpoint() == set()
    holder.checkpoint_path.write_text(json.dumps({"merged_source_ids": ["a", " ", 3]}), encoding="utf-8")
    assert holder.load_checkpoint() == {"a", "3"}
