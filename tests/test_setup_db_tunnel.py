"""scripts/setup-db-tunnel.sh: the steps that broke on a real install (UAT, 2026-11-29)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "setup-db-tunnel.sh"

# The script runs on the Linux or macOS machine that hosts Docker.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash on Linux or macOS"
)


def _run(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    """Source the script for its functions only, then run *body*."""
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; COOKDEX_TUNNEL_FUNCTIONS_ONLY=1; source "$0"; {body}', str(SCRIPT)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_commented_key_volume_is_uncommented(tmp_path: Path) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("services:\n  cookdex:\n    volumes:\n      - ./cache:/app/cache\n      # - ~/.ssh/cookdex_mealie:/app/.ssh/cookdex_mealie:ro\n")
    compose.chmod(0o640)
    result = _run(tmp_path, f'add_key_volume "{compose}"')
    assert result.returncode == 0, result.stderr
    assert "      - ~/.ssh/cookdex_mealie:/app/.ssh/cookdex_mealie:ro\n" in compose.read_text()
    assert "#" not in compose.read_text()
    assert compose.stat().st_mode & 0o777 == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == ["compose.yaml"]  # no temp file left


def test_a_missing_key_volume_is_added_after_the_last_app_volume(tmp_path: Path) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("services:\n  cookdex:\n    volumes:\n      - ./cache:/app/cache\n      - ./logs:/app/logs\n    ports:\n      - 4820:4820\n")
    result = _run(tmp_path, f'add_key_volume "{compose}"')
    assert result.returncode == 0, result.stderr
    lines = compose.read_text().splitlines()
    assert lines[5] == f"      - {tmp_path}/.ssh/cookdex_mealie:/app/.ssh/cookdex_mealie:ro"
    assert lines[6] == "    ports:"


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
def test_the_public_key_is_made_when_only_the_private_key_is_there(tmp_path: Path) -> None:
    key = tmp_path / "id_test"
    subprocess.run(["ssh-keygen", "-t", "ed25519", "-f", str(key), "-N", "", "-q"], check=True)
    expected = (tmp_path / "id_test.pub").read_text().split()[:2]
    (tmp_path / "id_test.pub").unlink()
    result = _run(tmp_path, f'ensure_public_key "{key}"')
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "id_test.pub").read_text().split()[:2] == expected


@pytest.mark.parametrize(
    ("ssh_says", "status", "ok", "expected"),
    [
        ("channel 0: open failed: administratively prohibited: open failed", 255, False, "AllowTcpForwarding yes"),
        ("channel 0: open failed: connect failed: Connection refused", 255, True, "nothing answers on localhost:5432"),
        ("Connection reset by peer", 255, True, "Couldn't check that the key can reach port 5432: Connection reset"),
        ("", 0, True, "The key can reach port 5432"),
    ],
)
def test_forwarding_is_checked_before_reporting_success(tmp_path: Path, ssh_says: str, status: int, ok: bool, expected: str) -> None:
    result = _run(tmp_path, f'ssh() {{ case "$*" in *"-W localhost:5432 tunnel@mealie.lan"*) ;; *) return 99 ;; esac; '
                            f'echo "{ssh_says}" >&2; return {status}; }}; check_forwarding tunnel@mealie.lan')
    assert (result.returncode == 0) is ok, result.stderr
    assert expected in result.stdout


def test_the_setup_stops_when_forwarding_is_off() -> None:
    assert '\ncheck_forwarding "$SSH_USER@$MEALIE_HOST" || exit 1\n' in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck isn't installed")
def test_shellcheck_is_clean() -> None:
    result = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout
