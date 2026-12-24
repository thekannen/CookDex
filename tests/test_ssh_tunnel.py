"""The database tunnel against a real SSH server: paramiko's own, on 127.0.0.1.

paramiko and sshtunnel come with the ``db`` extra, so the main CI job skips
this file and the "Direct database" job runs it.
"""
from __future__ import annotations

import logging
import socket
from contextlib import closing, suppress
from pathlib import Path
from threading import Thread

import pytest

from cookdex import db_client
from cookdex.db_client import DBConfig, DBWrapper, describe_connection_error

paramiko = pytest.importorskip("paramiko")
pytest.importorskip("sshtunnel")

SSH = "cookdex@127.0.0.1"


def _ed25519(path: Path):
    """An ed25519 key like the setup script's, written the way ssh-keygen does."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path.write_bytes(Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()))
    path.chmod(0o600)
    return paramiko.Ed25519Key(filename=str(path))


class _Server(paramiko.ServerInterface):
    def __init__(self, allowed, forwarding) -> None:
        self.allowed, self.forwarding = allowed, forwarding
        self.targets: dict[int, tuple[str, int]] = {}

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        return paramiko.AUTH_SUCCESSFUL if username == "cookdex" and key == self.allowed else paramiko.AUTH_FAILED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        self.targets[chanid] = destination
        return self.forwarding


class SshHost:
    """Accepts one user's key and forwards to wherever the client asks."""

    def __init__(self, host_key, allowed) -> None:
        self.host_key, self.allowed = host_key, allowed
        self.forwarding = paramiko.OPEN_SUCCEEDED
        self.dropping = False  # as OpenSSH does for a while after failed logins
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.transports: list = []
        self.servers: list = []
        self.connections = 0
        self.serving = Thread(target=self._serve, daemon=True)
        self.serving.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn) -> None:
        if self.dropping:
            conn.close()
            return
        transport = paramiko.Transport(conn)
        self.transports.append(transport)
        transport.add_server_key(self.host_key)
        server = _Server(self.allowed, self.forwarding)
        self.servers.append(server)
        try:
            transport.start_server(server=server)
            while (channel := transport.accept(20)) is not None:
                target = socket.create_connection(server.targets[channel.get_id()], timeout=5)
                for source, sink in ((channel, target), (target, channel)):
                    Thread(target=self._pump, args=(source, sink), daemon=True).start()
        except (paramiko.SSHException, OSError, EOFError):
            pass

    @staticmethod
    def _pump(source, sink) -> None:
        try:
            while data := source.recv(4096):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            sink.close()

    def close(self) -> None:
        # Closing alone leaves a waiting accept() to take one more connection on Linux.
        with suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()
        self.serving.join(5)
        for transport in self.transports:
            transport.close()


@pytest.fixture()
def database():
    """Stands in for PostgreSQL: answers each message with it reversed."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.sendall(conn.recv(64)[::-1])

    Thread(target=serve, daemon=True).start()
    yield listener.getsockname()[1]
    listener.close()


@pytest.fixture()
def tunnel_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, database: int):
    """(open a tunnel with a key file, the SSH host, its host key, the key it accepts)."""
    import sshtunnel

    # sshtunnel gives this logger its own handler, which outlives pytest's captured output.
    monkeypatch.setattr(logging.getLogger("paramiko.transport"), "disabled", True)
    host_key, login_key = _ed25519(tmp_path / "host"), _ed25519(tmp_path / "login")
    host = SshHost(host_key, login_key)
    monkeypatch.setattr(db_client, "_known_hosts_path", lambda: tmp_path / "known_hosts")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    # CookDex uses SSH's own port; the test server can't, so point both callers at its port.
    real_host_key = db_client._server_host_key

    class Forwarder(sshtunnel.SSHTunnelForwarder):
        def __init__(self, name, **kwargs) -> None:
            super().__init__((name, host.port), **kwargs)

    monkeypatch.setattr(sshtunnel, "SSHTunnelForwarder", Forwarder)
    monkeypatch.setattr(db_client, "_server_host_key", lambda name, **kw: real_host_key(name, **{**kw, "port": host.port}))

    def open_tunnel(key_file: str = "login"):
        wrapper = DBWrapper.__new__(DBWrapper)
        wrapper.config = DBConfig(kind="postgres", host="127.0.0.1", port=database, ssh_host="127.0.0.1",
                                  ssh_user="cookdex", ssh_key=str(tmp_path / key_file))
        wrapper.conn = wrapper.cursor = wrapper._tunnel = None
        return wrapper, wrapper._resolve_pg_endpoint()

    yield open_tunnel, host
    host.close()


def test_the_tunnel_carries_traffic_and_trusts_the_host_once(tunnel_setup, capsys) -> None:
    open_tunnel, _host = tunnel_setup
    for first in (True, False):
        wrapper, endpoint = open_tunnel()
        assert wrapper._tunnel.ssh_proxy is None  # the socket lent to sshtunnel isn't used twice
        try:
            with closing(socket.create_connection(endpoint, timeout=5)) as conn:
                conn.sendall(b"mealie")
                assert conn.recv(64) == b"eilaem"
        finally:
            wrapper._tunnel.stop()
        assert ("Trusted 127.0.0.1's SSH host key" in capsys.readouterr().out) is first


def test_a_proxy_command_from_the_ssh_config_makes_its_own_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    import sshtunnel

    monkeypatch.setattr(sshtunnel.SSHTunnelForwarder, "_get_transport", lambda self: self.ssh_proxy)
    monkeypatch.setattr(db_client, "_connect_ssh_host", lambda *_a: pytest.fail("connected past the proxy"))
    tunnel_class = db_client._tunnel_class()
    tunnel = tunnel_class.__new__(tunnel_class)
    tunnel.ssh_proxy = proxy = object()
    tunnel.is_alive = False  # never started; sshtunnel looks when the object is freed
    assert tunnel._get_transport() is proxy and tunnel.ssh_proxy is proxy


def test_a_different_host_key_is_refused_by_name(tunnel_setup, tmp_path: Path) -> None:
    open_tunnel, host = tunnel_setup
    open_tunnel()[0]._tunnel.stop()
    host.host_key = _ed25519(tmp_path / "rebuilt")
    before = host.connections
    with pytest.raises(db_client.HostKeyChangedError) as failure:
        open_tunnel()
    assert "key changed" in describe_connection_error(failure.value, ssh=SSH, database="mealie")
    assert host.connections == before + 1  # newer SSH servers penalise extra ones


@pytest.mark.parametrize("known", [True, False])
def test_a_refused_login_says_so(tunnel_setup, tmp_path: Path, known: bool) -> None:
    """#241: it said "refused the login, its key changed, or it didn't answer"."""
    open_tunnel, host = tunnel_setup
    _ed25519(tmp_path / "stranger")
    if known:
        open_tunnel()[0]._tunnel.stop()
    before = host.connections
    with pytest.raises(db_client.SSHLoginRefusedError) as failure:
        open_tunnel("stranger")
    assert host.connections == before + (1 if known else 2)  # first contact also reads the host's key
    message = describe_connection_error(failure.value, ssh=SSH, database="mealie")
    assert message.startswith(f"The SSH host refused the login ({SSH}).")


def test_a_host_that_is_off_is_not_called_a_refused_login(tunnel_setup) -> None:
    open_tunnel, host = tunnel_setup
    open_tunnel()[0]._tunnel.stop()
    host.close()
    with pytest.raises(Exception) as failure:
        open_tunnel()
    message = describe_connection_error(failure.value, ssh=SSH, database="mealie")
    assert message.startswith(f"Couldn't reach the SSH host ({SSH}).")


@pytest.mark.parametrize("rebuilt", [True, False])
def test_an_rsa_host_is_explained_too(tunnel_setup, tmp_path: Path, rebuilt: bool) -> None:
    """known_hosts says "ssh-rsa", a name paramiko 5 no longer accepts when asking for a key type."""
    open_tunnel, host = tunnel_setup
    host.host_key = paramiko.RSAKey.generate(2048)
    open_tunnel()[0]._tunnel.stop()
    _ed25519(tmp_path / "stranger")
    if rebuilt:
        host.host_key = paramiko.RSAKey.generate(2048)
    with pytest.raises(db_client.HostKeyChangedError if rebuilt else db_client.SSHLoginRefusedError):
        open_tunnel("login" if rebuilt else "stranger")


def test_a_host_offering_only_a_new_key_type_is_a_changed_key(tunnel_setup) -> None:
    open_tunnel, host = tunnel_setup
    open_tunnel()[0]._tunnel.stop()
    host.host_key = paramiko.RSAKey.generate(2048)
    with pytest.raises(db_client.HostKeyChangedError):
        open_tunnel()


@pytest.mark.parametrize("known", [True, False])
def test_a_host_dropping_connections_says_to_wait(tunnel_setup, known: bool) -> None:
    open_tunnel, host = tunnel_setup
    if known:
        open_tunnel()[0]._tunnel.stop()
    host.dropping = True
    with pytest.raises(Exception) as failure:
        open_tunnel()
    message = describe_connection_error(failure.value, ssh=SSH, database="mealie")
    assert message.startswith(f"The SSH host ended the connection before the login ({SSH}).")
    assert "wait a minute" in message


def test_a_host_that_never_answers_is_given_up_on(tunnel_setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host that's switched off: sshtunnel's own connect waited over a minute."""
    open_tunnel, _host = tunnel_setup
    open_tunnel()[0]._tunnel.stop()
    waits = []

    def silent(_address, timeout=None):
        waits.append(timeout)
        raise TimeoutError("timed out")

    monkeypatch.setattr(db_client.socket, "create_connection", silent)
    with pytest.raises(db_client.SSHHostUnreachableError):
        open_tunnel()
    assert waits == [db_client.SSH_CONNECT_TIMEOUT]  # tried once, with a limit


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED, "won't forward to mealie"),
        (paramiko.OPEN_FAILED_CONNECT_FAILED, "nothing answered at mealie"),
        (paramiko.OPEN_FAILED_RESOURCE_SHORTAGE, "Couldn't connect to mealie"),
    ],
)
def test_a_login_that_works_but_a_forward_that_doesnt_is_explained(
    tunnel_setup, monkeypatch: pytest.MonkeyPatch, answer: int, expected: str
) -> None:
    """Alpine turns forwarding off for everyone; the database driver only says the connection closed."""
    pytest.importorskip("psycopg2")
    open_tunnel, host = tunnel_setup
    wrapper = open_tunnel()[0]
    wrapper._tunnel.stop()
    host.forwarding = answer
    tunnels, explain = [], db_client.explain_forwarding_failure
    monkeypatch.setattr(db_client, "explain_forwarding_failure", lambda tunnel, *rest: (tunnels.append(tunnel), explain(tunnel, *rest)))
    with pytest.raises(Exception) as failure:
        DBWrapper(wrapper.config)
    assert not tunnels[0].is_active and not tunnels[0].is_alive  # nothing left open
    # The setup script's key reaches only the database, so that's all it may ask for.
    assert {target for server in host.servers for target in server.targets.values()} == {("127.0.0.1", wrapper.config.port)}
    assert expected in describe_connection_error(failure.value, ssh=SSH, database="mealie")
