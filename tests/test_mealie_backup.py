from __future__ import annotations

import json
import sys
from pathlib import Path

import requests

from cookdex import mealie_backup


class FakeMealie:
    """/admin/backups with a clock, so each new backup is newer than the last."""

    def __init__(self, backups: list[tuple[str, str]]) -> None:
        self.backups = [{"name": name, "date": date, "size": "1 MB"} for name, date in backups]
        self.deleted: list[str] = []
        self.clock = 0

    def request_json(self, method, path, **kwargs):
        if (method, path) == ("GET", "/admin/backups"):
            return {"imports": [dict(b) for b in self.backups], "templates": []}
        if (method, path) == ("POST", "/admin/backups"):
            self.clock += 1
            name = f"mealie_v3.29.0_2026.10.0{self.clock}.03.00.00.zip"
            self.backups.append({"name": name, "date": f"2026-10-0{self.clock}T03:00:00Z", "size": "1 MB"})
            return {"message": "Backup created successfully"}
        if method == "DELETE" and path.startswith("/admin/backups/"):
            name = path.rsplit("/", 1)[1]
            self.deleted.append(name)
            self.backups = [b for b in self.backups if b["name"] != name]
            return {}
        raise AssertionError((method, path))


def _ledger(tmp_path: Path, entries: list[tuple[str, str]]) -> Path:
    path = tmp_path / "backup_ledger.json"
    mealie_backup.write_ledger(path, [{"name": n, "kind": k, "created_at": ""} for n, k in entries])
    return path


def test_prune_only_touches_backups_cookdex_made(tmp_path):
    nightly = [
        # Across a Mealie upgrade: sorting by name would call the v3.28 ones newest.
        ("mealie_v3.28.0_2026.09.28.03.00.00.zip", "2026-09-28T03:00:00Z"),
        ("mealie_v3.28.0_2026.09.29.03.00.00.zip", "2026-09-29T03:00:00Z"),
        ("mealie_v3.29.0_2026.09.30.03.00.00.zip", "2026-09-30T03:00:00Z"),
    ]
    mine = [
        ("mealie_v3.28.0_2026.09.01.12.00.00.zip", "2026-09-01T12:00:00Z"),  # made in Mealie by hand
        ("before-upgrade.zip", "2026-08-01T00:00:00Z"),  # uploaded; sorts first by name
    ]
    pre_change = [("mealie_v3.28.0_2026.09.27.10.00.00.zip", "2026-09-27T10:00:00Z")]
    client = FakeMealie(nightly + mine + pre_change)
    ledger = _ledger(tmp_path, [(n, "cookdex") for n, _ in nightly] + [(n, "pre-change") for n, _ in pre_change])

    deleted = mealie_backup.prune_backups(client, 2, ledger=ledger)

    assert deleted == (1, 0)
    assert client.deleted == ["mealie_v3.28.0_2026.09.28.03.00.00.zip"]  # the oldest nightly by date
    remaining = {b["name"] for b in client.backups}
    assert {n for n, _ in mine + pre_change} <= remaining
    assert "mealie_v3.28.0_2026.09.28.03.00.00.zip" not in {e["name"] for e in mealie_backup.read_ledger(ledger)}


def test_new_backups_are_recorded_and_pre_change_ones_trimmed_separately(tmp_path, monkeypatch):
    client = FakeMealie([("mealie_v3.28.0_2026.09.01.12.00.00.zip", "2026-09-01T12:00:00Z")])
    ledger = tmp_path / "backup_ledger.json"
    monkeypatch.setattr(mealie_backup, "PRE_CHANGE_KEEP", 2)

    assert mealie_backup.create_backup(client, kind="cookdex", ledger=ledger)
    for _ in range(3):
        mealie_backup.create_backup(client, kind="pre-change", ledger=ledger)
        mealie_backup.prune_backups(client, mealie_backup.PRE_CHANGE_KEEP, kind="pre-change", ledger=ledger)

    kinds = {e["name"]: e["kind"] for e in mealie_backup.read_ledger(ledger)}
    assert sorted(kinds.values()) == ["cookdex", "pre-change", "pre-change"]
    assert client.deleted == ["mealie_v3.29.0_2026.10.02.03.00.00.zip"]  # oldest pre-change only
    assert "mealie_v3.28.0_2026.09.01.12.00.00.zip" in {b["name"] for b in client.backups}


def test_existing_installs_start_with_no_ledger_and_prune_nothing(tmp_path):
    client = FakeMealie([(f"mealie_v3.28.0_2026.09.0{i}.03.00.00.zip", f"2026-09-0{i}T03:00:00Z") for i in range(1, 10)])
    assert mealie_backup.prune_backups(client, 7, ledger=tmp_path / "missing.json") == (0, 0)
    assert client.deleted == []


class FlakyMealie(FakeMealie):
    """Deletes fail, and the backup list can stop answering after a set number of reads."""

    def __init__(self, backups, *, list_ok=None, delete_ok=True):
        super().__init__(backups)
        self.list_ok = list_ok
        self.delete_ok = delete_ok

    def request_json(self, method, path, **kwargs):
        if (method, path) == ("GET", "/admin/backups") and self.list_ok is not None:
            if self.list_ok <= 0:
                raise requests.HTTPError("GET /admin/backups failed (500)")
            self.list_ok -= 1
        if method == "DELETE" and not self.delete_ok:
            raise requests.HTTPError(f"DELETE {path} failed (500)")
        return super().request_json(method, path, **kwargs)


def _nightlies(count):
    return [(f"mealie_v3.29.0_2026.09.0{i}.03.00.00.zip", f"2026-09-0{i}T03:00:00Z") for i in range(1, count + 1)]


def test_prune_counts_backups_it_could_not_delete(tmp_path):
    client = FlakyMealie(_nightlies(3), delete_ok=False)
    ledger = _ledger(tmp_path, [(n, "cookdex") for n, _ in _nightlies(3)])

    assert mealie_backup.prune_backups(client, 1, ledger=ledger) == (0, 2)
    # Nothing was deleted, so the ledger still knows all three.
    assert len(mealie_backup.read_ledger(ledger)) == 3


def _run_main(monkeypatch, tmp_path, client, argv):
    monkeypatch.setattr(sys, "argv", ["mealie_backup", *argv])
    monkeypatch.setattr(mealie_backup, "MealieApiClient", lambda **_kw: client)
    monkeypatch.setattr(mealie_backup, "resolve_mealie_url", lambda: "http://mealie.test/api")
    monkeypatch.setattr(mealie_backup, "resolve_mealie_api_key", lambda required=False: "token")
    monkeypatch.setattr(mealie_backup, "default_ledger_path", lambda: tmp_path / "backup_ledger.json")
    return mealie_backup.main()


def _summary(capsys):
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[summary] ")]
    assert lines, "no summary emitted"
    return json.loads(lines[-1].removeprefix("[summary] "))


def test_prune_only_with_failed_deletes_reports_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    _ledger(tmp_path, [(n, "cookdex") for n, _ in _nightlies(3)])
    client = FlakyMealie(_nightlies(3), delete_ok=False)

    assert _run_main(monkeypatch, tmp_path, client, ["--prune-only", "1"]) == 1
    summary = _summary(capsys)
    assert summary["Pruned"] == 0
    assert summary["Failed"] == 2


def test_prune_listing_failure_after_backup_still_reports_the_backup(tmp_path, monkeypatch, capsys):
    # Two reads work (before and after creating); the prune's read fails.
    client = FlakyMealie(_nightlies(1), list_ok=2)

    assert _run_main(monkeypatch, tmp_path, client, ["--prune", "3"]) == 1
    summary = _summary(capsys)
    assert summary["Created"] == 1
    assert "failed (500)" in summary["Prune Failed"]


def test_pre_change_backup_is_not_blocked_by_a_prune_failure(tmp_path, monkeypatch, capsys):
    """The restore point exists, so the change it guards should go ahead."""
    client = FlakyMealie(_nightlies(1), list_ok=1)  # even recording the new backup can't list

    assert _run_main(monkeypatch, tmp_path, client, ["--kind", "pre-change"]) == 0
    summary = _summary(capsys)
    assert summary["Created"] == 1
    assert "Prune Failed" in summary
    assert len(client.backups) == 2


def test_pre_change_backup_creation_failure_still_blocks(tmp_path, monkeypatch):
    client = FlakyMealie(_nightlies(1), list_ok=0)

    assert _run_main(monkeypatch, tmp_path, client, ["--kind", "pre-change"]) == 1


def test_the_task_builder_marks_the_before_change_backup():
    from cookdex.webui_server.tasks import TaskRegistry

    execution = TaskRegistry().build_execution("clean-recipes", {"dry_run": False, "backup_first": True})
    assert execution.pre_commands and execution.pre_commands[0][-2:] == ["--kind", "pre-change"]


def test_backup_wait_comes_from_settings_and_is_bounded():
    assert mealie_backup.backup_timeout_seconds({}) == 30 * 60
    assert mealie_backup.backup_timeout_seconds({"MEALIE_BACKUP_TIMEOUT_MINUTES": "60"}) == 60 * 60
    assert mealie_backup.backup_timeout_seconds({"MEALIE_BACKUP_TIMEOUT_MINUTES": "9999"}) == 240 * 60
    assert mealie_backup.backup_timeout_seconds({"MEALIE_BACKUP_TIMEOUT_MINUTES": "soon"}) == 30 * 60


def test_backup_uses_the_wait_and_says_when_it_ran_out(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MEALIE_BACKUP_TIMEOUT_MINUTES", "45")
    client = FakeMealie([])
    seen = {}

    def slow(method, path, **kwargs):
        if method == "POST":
            seen["timeout"] = kwargs.get("timeout")
            raise requests.HTTPError("POST /admin/backups failed") from requests.exceptions.ReadTimeout("slow")
        return FakeMealie.request_json(client, method, path, **kwargs)

    client.request_json = slow
    assert mealie_backup.create_backup(client, ledger=tmp_path / "ledger.json") is False
    assert seen["timeout"] == 45 * 60
    assert "within 45 minutes" in capsys.readouterr().out


class _SomeoneElseBacksUpToo(FakeMealie):
    """Another backup lands in Mealie while CookDex's request is running."""

    def __init__(self, backups, *, message: str = "Backup created successfully") -> None:
        super().__init__(backups)
        self.message = message

    def request_json(self, method, path, **kwargs):
        if (method, path) == ("POST", "/admin/backups"):
            self.backups.append({"name": "made-by-hand.zip", "date": "2026-10-05T03:00:00Z", "size": "1 MB"})
            super().request_json(method, path, **kwargs)
            return {"message": self.message.format(name=self.backups[-1]["name"])}
        return super().request_json(method, path, **kwargs)


def test_a_backup_someone_else_made_meanwhile_is_not_recorded(tmp_path, capsys):
    client = _SomeoneElseBacksUpToo([])
    ledger = tmp_path / "backup_ledger.json"

    assert mealie_backup.create_backup(client, ledger=ledger)

    assert mealie_backup.read_ledger(ledger) == []
    assert "can't tell which is its own" in capsys.readouterr().out
    mealie_backup.prune_backups(client, 1, ledger=ledger)
    assert client.deleted == []


def test_the_backup_the_response_names_is_the_one_recorded(tmp_path):
    client = _SomeoneElseBacksUpToo([], message="Backup created at {name}")
    ledger = tmp_path / "backup_ledger.json"

    assert mealie_backup.create_backup(client, ledger=ledger)

    assert [e["name"] for e in mealie_backup.read_ledger(ledger)] == ["mealie_v3.29.0_2026.10.01.03.00.00.zip"]
