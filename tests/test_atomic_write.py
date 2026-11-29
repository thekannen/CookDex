from __future__ import annotations

import os

import pytest

from cookdex.atomic_write import atomic_write_bytes, atomic_write_text


def test_replaces_the_file_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "report.json"
    target.write_text("old", encoding="utf-8")

    atomic_write_text(target, "crème\nbrûlée")

    assert target.read_text(encoding="utf-8") == "crème\nbrûlée"
    assert target.read_bytes() == f"crème{os.linesep}brûlée".encode("utf-8")
    atomic_write_bytes(target, b"bytes")
    assert target.read_bytes() == b"bytes"
    assert list(tmp_path.iterdir()) == [target]


def test_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    target = tmp_path / "checkpoint.json"
    target.write_text("old", encoding="utf-8")

    def full_disk(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", full_disk)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_text(target, "new")

    assert target.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [target]
