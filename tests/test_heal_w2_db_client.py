"""T18 and S3: MealieDBClient transactions, dry runs and the SSH tunnel's host key."""
from __future__ import annotations

import sqlite3
import sys
import types

import pytest

from cookdex import db_client
from cookdex.db_client import DBConfig, MealieDBClient

_SCHEMA = """
CREATE TABLE recipes (id CHAR(32) PRIMARY KEY, slug VARCHAR, name VARCHAR, group_id CHAR(32));
CREATE TABLE tags (id CHAR(32) PRIMARY KEY, group_id CHAR(32), name VARCHAR, slug VARCHAR);
CREATE TABLE recipes_to_tags (recipe_id CHAR(32), tag_id CHAR(32));
INSERT INTO recipes VALUES ('r1', 'soup', 'Soup', 'g1');
"""


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "mealie.db"
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA)
    conn.commit()
    conn.close()
    monkeypatch.setenv("MEALIE_DB_TYPE", "sqlite")
    monkeypatch.setenv("MEALIE_SQLITE_PATH", str(path))
    return path


def _rows(path, table):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - test constant
    finally:
        conn.close()


def test_an_exception_inside_with_rolls_back_tag_and_link_writes(db_path) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with MealieDBClient() as client:
            tag_id = client.ensure_tag("Soup Night", "g1", dry_run=False)
            assert client.link_tag("r1", tag_id, dry_run=False)
            raise RuntimeError("boom")
    assert _rows(db_path, "tags") == 0
    assert _rows(db_path, "recipes_to_tags") == 0


def test_a_clean_exit_commits(db_path) -> None:
    with MealieDBClient() as client:
        tag_id = client.ensure_tag("Soup Night", "g1", dry_run=False)
        client.link_tag("r1", tag_id, dry_run=False)
    assert _rows(db_path, "tags") == 1
    assert _rows(db_path, "recipes_to_tags") == 1


def test_dry_run_ids_write_nothing(db_path) -> None:
    with MealieDBClient() as client:
        tag_id = client.ensure_tag("Soup Night", "g1")
        assert tag_id == "dry-run-id"
        assert client.link_tag("r1", tag_id) is True  # reported as would-link
    assert _rows(db_path, "tags") == 0
    assert _rows(db_path, "recipes_to_tags") == 0


# --- S3: the tunnel only connects to a host whose key was saved by Detect ---


@pytest.fixture
def known_hosts(tmp_path, monkeypatch):
    """The host-key check reads known_hosts with paramiko, from the optional ``db`` extra."""
    pytest.importorskip("paramiko")
    path = tmp_path / "known_hosts"
    monkeypatch.setattr(db_client, "_known_hosts_path", lambda: str(path))
    return path


@pytest.fixture
def fake_tunnel(monkeypatch, tmp_path):
    """Record what the tunnel would be built with; never open a connection."""
    built: list[dict] = []

    class Forwarder:
        local_bind_port = 15432

        def __init__(self, host, **kwargs):
            built.append({"host": host, **kwargs})

        def start(self):
            return None

        def stop(self):
            return None

    monkeypatch.setitem(sys.modules, "sshtunnel", types.SimpleNamespace(SSHTunnelForwarder=Forwarder))
    key = tmp_path / "id"
    key.write_text("not used")
    return built, str(key)


def _wrapper(ssh_key: str) -> db_client.DBWrapper:
    wrapper = db_client.DBWrapper.__new__(db_client.DBWrapper)
    wrapper.config = DBConfig(kind="postgres", host="db", port=5432, ssh_host="mealie.lan", ssh_key=ssh_key)
    wrapper._tunnel = None
    return wrapper


def test_tunnel_refuses_a_host_with_no_saved_key(known_hosts, fake_tunnel) -> None:
    built, key = fake_tunnel
    with pytest.raises(RuntimeError, match="Detect"):
        _wrapper(key)._resolve_pg_endpoint()
    assert built == []


def test_tunnel_checks_the_saved_host_key(known_hosts, fake_tunnel) -> None:
    import paramiko

    built, key = fake_tunnel
    saved = paramiko.RSAKey.generate(1024)
    host_keys = paramiko.HostKeys()
    host_keys.add("mealie.lan", saved.get_name(), saved)
    host_keys.save(str(known_hosts))

    assert _wrapper(key)._resolve_pg_endpoint() == ("127.0.0.1", 15432)
    assert built[0]["host"] == "mealie.lan"
    assert built[0]["ssh_host_key"].asbytes() == saved.asbytes()
