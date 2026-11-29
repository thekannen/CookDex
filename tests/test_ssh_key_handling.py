"""The SSH key is used where it's mounted; no copy is left in the container (UAT 2026-11-29)."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from cookdex import db_client
from cookdex.webui_server import db_detect

ROOT = Path(__file__).resolve().parents[1]

# ssh's own key checks, and these tests of them, rely on POSIX file modes.
POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX only")


def _record_ssh(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> list[dict]:
    seen: list[dict] = []

    def fake_run(argv, **_kwargs):
        config = Path(argv[argv.index("-F") + 1]).read_text()
        key = next(line.split(None, 1)[1].strip('"') for line in config.splitlines() if "IdentityFile" in line)
        seen.append({"key": key, "mode": stat.S_IMODE(os.stat(key).st_mode), "text": Path(key).read_text()})
        if fail:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    monkeypatch.setattr(db_detect.subprocess, "run", fake_run)
    return seen


@POSIX_ONLY
def test_a_key_others_can_read_gets_a_private_copy_that_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / "cookdex_mealie"
    key.write_text("PRIVATE KEY")
    key.chmod(0o644)  # a read-only mount often looks like this; ssh refuses it
    seen = _record_ssh(monkeypatch)
    assert db_detect._subprocess_ssh("mealie.lan", "cookdex", str(key), "true", 5) == ("ok", "", 0)
    [call] = seen
    assert call["key"] != str(key) and call["mode"] == 0o600 and call["text"] == "PRIVATE KEY"
    assert not Path(call["key"]).parent.exists()


@POSIX_ONLY
def test_the_copy_is_removed_when_ssh_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / "cookdex_mealie"
    key.write_text("PRIVATE KEY")
    key.chmod(0o640)
    seen = _record_ssh(monkeypatch, fail=True)
    with pytest.raises(subprocess.TimeoutExpired):
        db_detect._subprocess_ssh("mealie.lan", "cookdex", str(key), "true", 5)
    assert not Path(seen[0]["key"]).parent.exists()


@POSIX_ONLY
def test_a_private_key_is_used_where_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / "cookdex_mealie"
    key.write_text("PRIVATE KEY")
    key.chmod(0o600)
    seen = _record_ssh(monkeypatch)
    db_detect._subprocess_ssh("mealie.lan", "cookdex", str(key), "true", 5)
    assert seen[0]["key"] == str(key)


def test_a_private_copy_never_outlives_the_call(tmp_path: Path) -> None:
    """On every platform: a copy made for the ssh binary is gone once the block ends."""
    key = tmp_path / "cookdex_mealie"
    key.write_text("PRIVATE KEY")
    key.chmod(0o644)  # on Windows this only clears read-only; there a copy is always made
    with db_detect._key_ssh_accepts(str(key)) as used:
        assert Path(used).read_text() == "PRIVATE KEY"
    if used != str(key):
        assert not Path(used).exists() and not Path(used).parent.exists()
    assert key.read_text() == "PRIVATE KEY"


def test_keys_are_looked_for_in_the_mount_and_the_memory_copy_not_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "/tmp/.ssh-app" not in db_client.SSH_KEY_DIRS
    assert db_client.SSH_KEY_DIRS == ("/app/.ssh", "/dev/shm/cookdex-ssh")
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "cookdex_mealie").write_text("PRIVATE KEY")
    monkeypatch.setenv("HOME", str(tmp_path / "nonexistent"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nonexistent"))  # what expanduser reads on Windows
    monkeypatch.setattr(db_detect, "SSH_KEY_DIRS", (str(mount),))
    assert db_detect._validated_ssh_key_path("/app/.ssh/cookdex_mealie") == os.path.realpath(mount / "cookdex_mealie")


def test_the_entrypoint_leaves_no_copy_on_disk() -> None:
    script = (ROOT / "scripts" / "docker" / "entrypoint.sh").read_text()
    assert "rm -rf /tmp/.ssh-app" in script
    assert 'SSH_DIR="/tmp/.ssh-app"' not in script
    assert 'SSH_DIR="/dev/shm/cookdex-ssh"' in script
    assert '[ -r "$k" ]' in script and "gosu app sh -c" in script  # no copy when the app user can read the mount
