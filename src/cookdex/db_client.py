"""Direct Mealie database client for high-throughput bulk operations.

Bypasses the HTTP API for operations that would otherwise require thousands of
individual PATCH/GET calls.  Uses raw parameterized SQL against the same
PostgreSQL (or SQLite) database that Mealie itself uses.

Supported operations
--------------------
  bulk_update_yield     – UPDATE recipe yield fields in a single transaction.
  get_recipe_rows       – SELECT all recipe rows with quality-scoring fields.
  get_group_id          – Resolve the authenticated API user's group UUID.

Configuration (environment variables)
--------------------------------------
  MEALIE_DB_URL           : one connection string, e.g.
                            postgresql://mealie:secret@postgres:5432/mealie
                            sqlite:////app/data/mealie.db
                            (unset → DB disabled)

  PostgreSQL via auto SSH tunnel (when PostgreSQL only listens on its own host):
    MEALIE_DB_SSH_HOST    : SSH host, e.g. 192.168.1.100
    MEALIE_DB_SSH_USER    : SSH user (default: root)
    MEALIE_DB_SSH_KEY     : path to private key (default: ~/.ssh/cookdex_mealie)
    The host and port in MEALIE_DB_URL are then as seen from the SSH host.

  Older setups may still use MEALIE_DB_TYPE with MEALIE_PG_HOST, _PORT, _DB,
  _USER and _PASS (or MEALIE_SQLITE_PATH); those keep working.
"""
from __future__ import annotations

import logging
import os
import re
import socket
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Mapping, Optional
from urllib.parse import quote, unquote, urlsplit

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------

def _env(key: str, default: str = "", env: Optional[Mapping[str, str]] = None) -> str:
    source = os.environ if env is None else env
    return str(source.get(key, default) or default).strip()


@dataclass(frozen=True)
class DBConfig:
    """Where Mealie's database is and how to reach it."""

    kind: str  # "postgres" or "sqlite"
    host: str = "localhost"
    port: int = 5432
    database: str = "mealie_db"
    user: str = "mealie__user"
    password: str = ""
    sqlite_path: str = "/app/data/mealie.db"
    ssh_host: str = ""
    ssh_user: str = "root"
    ssh_key: str = ""

    def describe(self) -> str:
        """Where this points, without the password."""
        if self.kind == "sqlite":
            return f"SQLite file {self.sqlite_path}"
        where = f"{self.user}@{self.host}:{self.port}/{self.database}"
        return f"{where} through {self.ssh_user}@{self.ssh_host}" if self.ssh_host else where


def parse_db_url(url: str) -> dict[str, Any]:
    """Split a postgresql:// or sqlite:// connection string into DBConfig fields."""
    raw = url.strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower().split("+", 1)[0]
    if scheme in {"postgres", "postgresql"}:
        if not parts.hostname:
            raise ValueError("The connection string needs a host, like postgresql://user:password@host:5432/mealie.")
        try:
            port = parts.port or 5432
        except ValueError as exc:
            raise ValueError("The port in the connection string isn't a number.") from exc
        database = unquote(parts.path.lstrip("/")) or "mealie"
        return {
            "kind": "postgres",
            "host": parts.hostname,
            "port": port,
            "database": database,
            "user": unquote(parts.username or "") or "mealie",
            "password": unquote(parts.password or ""),
        }
    if scheme == "sqlite":
        # sqlite:////abs/path.db → /abs/path.db ; sqlite:///rel.db → rel.db
        path = raw.split("://", 1)[1]
        path = path[1:] if path.startswith("/") else path
        if not path:
            raise ValueError("The connection string needs the path to mealie.db, like sqlite:////app/data/mealie.db.")
        return {"kind": "sqlite", "sqlite_path": unquote(path)}
    raise ValueError("Use a connection string that starts with postgresql:// or sqlite://.")


def build_db_url(fields: Mapping[str, Any]) -> str:
    """The connection string for DBConfig-style fields (the inverse of parse_db_url)."""
    if str(fields.get("kind", "")).startswith("sqlite"):
        return "sqlite:///" + str(fields.get("sqlite_path") or "/app/data/mealie.db")
    user = quote(str(fields.get("user") or "mealie"), safe="")
    password = str(fields.get("password") or "")
    auth = f"{user}:{quote(password, safe='')}" if password else user
    host = str(fields.get("host") or "localhost")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = str(fields.get("port") or "5432")
    database = quote(str(fields.get("database") or "mealie"), safe="")
    return f"postgresql://{auth}@{host}:{port}/{database}"


def legacy_db_fields(env: Optional[Mapping[str, str]] = None) -> Optional[dict[str, Any]]:
    """DBConfig fields from the older MEALIE_DB_TYPE / MEALIE_PG_* settings, if set."""
    kind = _env("MEALIE_DB_TYPE", env=env).lower()
    if kind in {"postgres", "postgresql"}:
        return {
            "kind": "postgres",
            "host": _env("MEALIE_PG_HOST", "localhost", env),
            "port": int(_env("MEALIE_PG_PORT", "5432", env) or 5432),
            "database": _env("MEALIE_PG_DB", "mealie_db", env),
            "user": _env("MEALIE_PG_USER", "mealie__user", env),
            "password": _env("MEALIE_PG_PASS", env=env),
        }
    if kind == "sqlite":
        return {"kind": "sqlite", "sqlite_path": _env("MEALIE_SQLITE_PATH", "/app/data/mealie.db", env)}
    return None


def db_config(env: Optional[Mapping[str, str]] = None) -> Optional[DBConfig]:
    """The configured database, or None when Direct DB isn't set up.

    Raises ValueError when MEALIE_DB_URL is set but can't be read.
    """
    url = _env("MEALIE_DB_URL", env=env)
    fields = parse_db_url(url) if url else legacy_db_fields(env)
    if fields is None:
        return None
    return DBConfig(
        **fields,
        ssh_host=_env("MEALIE_DB_SSH_HOST", env=env),
        ssh_user=_env("MEALIE_DB_SSH_USER", "root", env) or "root",
        ssh_key=_env("MEALIE_DB_SSH_KEY", env=env),
    )


def db_type(env: Optional[Mapping[str, str]] = None) -> str:
    try:
        config = db_config(env)
    except ValueError:
        return ""
    return config.kind if config else ""


def is_db_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return bool(db_type(env))


def wants_db(requested: bool) -> bool:
    """Use the database when asked to, or whenever it's connected."""
    return bool(requested) or is_db_enabled()


# ---------------------------------------------------------------------------
# DBWrapper — thin abstraction over psycopg2 / sqlite3
# ---------------------------------------------------------------------------

# Where an SSH key may be, besides ~/.ssh: the documented Docker mount, and
# the memory-only copy the entrypoint makes when the app user can't read
# the mount (see scripts/docker/entrypoint.sh).
SSH_KEY_DIRS = ("/app/.ssh", "/dev/shm/cookdex-ssh")


def _known_hosts_path() -> str:
    """Where CookDex keeps the SSH host keys it trusts.

    Next to state.db (``/app/cache/webui`` in the image), the folder that
    survives a container being recreated. The app user has no home folder
    there, and a file in /tmp was forgotten on every recreate, so the next
    Detect trusted whatever key the host showed. Outside a container this is
    the same folder: CookDex never writes to your own ~/.ssh/known_hosts,
    though it does honour keys you already trust there (see
    check_or_trust_host_key).
    """
    from .config import state_db_path

    return str(state_db_path().parent / "known_hosts")


def _personal_known_hosts() -> str:
    """The user's own known_hosts, read only, or "" when there is none."""
    path = os.path.realpath(os.path.expanduser("~/.ssh/known_hosts"))
    return path if os.path.isfile(path) else ""


def _load_host_keys(path: str) -> Any:
    import paramiko  # type: ignore[import]  # installed with sshtunnel

    host_keys = paramiko.HostKeys()
    if path and os.path.isfile(path):
        host_keys.load(path)
    return host_keys


class HostKeyChangedError(Exception):
    """A host showed a different SSH key than the one CookDex trusted for it."""


class SSHLoginRefusedError(Exception):
    """The host showed the trusted key but didn't accept the login."""


class SSHHostUnreachableError(Exception):
    """The SSH host didn't answer."""


class SSHConnectionDroppedError(Exception):
    """The SSH host ended the connection before a login could be tried."""


class SSHForwardingRefusedError(Exception):
    """The login worked, but the SSH host won't forward to the database's address."""


class DatabasePortClosedError(Exception):
    """The SSH host tried to reach the database, and nothing answered."""


SSH_CONNECT_TIMEOUT = 10.0


def _connect_ssh_host(ssh_host: str, port: int = 22) -> socket.socket:
    """Connect with a time limit: paramiko and sshtunnel would wait as long as the OS does."""
    try:
        return socket.create_connection((ssh_host, port), timeout=SSH_CONNECT_TIMEOUT)
    except OSError as exc:
        raise SSHHostUnreachableError(f"Couldn't reach '{ssh_host}'.") from exc


class _ConnectedSocket(socket.socket):
    """A connected socket for sshtunnel, which calls connect() on any it is given."""

    def connect(self, _address: Any) -> None:
        return None


def _tunnel_class() -> Any:
    """sshtunnel's forwarder, with a time limit on its connect and a reason when it fails.

    sshtunnel logs why it couldn't connect and then raises one general error.
    The errors raised here are ones it doesn't catch, so they reach the caller
    without a second connection to ask again: OpenSSH 9.8+ counts connections
    that don't log in against the client's address (PerSourcePenalties).
    """
    import paramiko  # type: ignore[import]
    from sshtunnel import SSHTunnelForwarder  # type: ignore[import]

    class Tunnel(SSHTunnelForwarder):
        def _get_transport(self) -> Any:
            if self.ssh_proxy:  # a ProxyCommand from ~/.ssh/config makes its own connection
                return super()._get_transport()
            sock = _connect_ssh_host(self.ssh_host, self.ssh_port)
            self.ssh_proxy = _ConnectedSocket(fileno=sock.detach())
            try:
                return super()._get_transport()
            finally:
                self.ssh_proxy = None

        def _connect_to_gateway(self) -> None:
            try:
                super()._connect_to_gateway()
            except (paramiko.SSHException, OSError, EOFError) as exc:
                transport = getattr(self, "_transport", None)
                if transport is not None:
                    transport.close()
                reason = str(exc).lower()
                if "bad host key" in reason or "no acceptable host key" in reason:
                    # Only the trusted key's type is asked for, so a host with other types has none to show.
                    raise HostKeyChangedError(f"Host key for '{self.ssh_host}' has changed.") from exc
                if "protocol banner" in reason or isinstance(exc, (EOFError, ConnectionError)):
                    raise SSHConnectionDroppedError(f"'{self.ssh_host}' ended the connection before the login.") from exc
                raise
            if not self.is_active:  # sshtunnel keeps a refused login to itself
                raise SSHLoginRefusedError(f"'{self.ssh_host}' refused the login.")

    return Tunnel


def host_key_fingerprint(key: Any) -> str:
    """The key's SHA256 fingerprint, written as ssh-keygen -l shows it."""
    import base64
    import hashlib

    digest = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode("ascii").rstrip("=")
    return f"{key.get_name()} SHA256:{digest}"


def _stored_host_keys(ssh_host: str, own: Any = None) -> dict[str, Any]:
    """Keys trusted for *ssh_host* by type: CookDex's own, then ~/.ssh's (read only)."""
    own = _load_host_keys(_known_hosts_path()) if own is None else own
    found = dict(_load_host_keys(_personal_known_hosts()).lookup(ssh_host) or {})
    found.update(own.lookup(ssh_host) or {})
    return found


def check_or_trust_host_key(ssh_host: str, key: Any) -> bool:
    """Trust on first use: True when *key* was already trusted, False when it is saved now.

    Keys are looked up in CookDex's own known_hosts, then in ~/.ssh's (read
    only). Raises HostKeyChangedError when a different key of the same type
    was trusted before, which is what a changed host, or someone in between,
    looks like.
    """
    path = _known_hosts_path()
    own = _load_host_keys(path)
    stored = _stored_host_keys(ssh_host, own).get(key.get_name())
    if stored is not None:
        if stored == key:
            return True
        raise HostKeyChangedError(f"Host key for '{ssh_host}' has changed.")
    if own.lookup(ssh_host):
        # CookDex pinned this host with a key of another type. A host that
        # suddenly offers a new type looks the same as someone in between.
        raise HostKeyChangedError(f"Host key for '{ssh_host}' has changed (a different key type).")
    own.add(ssh_host, key.get_name(), key)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    # Written beside it, made owner-only, then swapped in: a crash can't
    # leave half a trust store, and the file is never readable by others.
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        own.save(tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return False


def _server_host_key(ssh_host: str, *, port: int = 22) -> Any:
    """The key *ssh_host* shows, read in a key exchange that never logs in.

    OpenSSH 9.8+ counts a connection that doesn't log in against the
    client's address (PerSourcePenalties), so the tunnel calls this only
    on first use, never on every run.
    """
    import paramiko  # type: ignore[import]

    sock = _connect_ssh_host(ssh_host, port)
    try:
        transport = paramiko.Transport(sock)
    except Exception:
        sock.close()
        raise
    try:
        transport.start_client(timeout=SSH_CONNECT_TIMEOUT)
        return transport.get_remote_server_key()
    finally:
        transport.close()


def tunnel_host_key(ssh_host: str) -> Any:
    """The host key the database tunnel must see.

    A stored key is handed to the tunnel, which refuses any other, with no
    extra connection. With none stored, as on an install set up before
    CookDex checked host keys, the key is read and trusted on first use,
    the way Detect always has, and the run says so with its fingerprint.
    """
    stored = _stored_host_keys(ssh_host)
    if stored:
        return next(iter(stored.values()))
    key = _server_host_key(ssh_host)
    if not check_or_trust_host_key(ssh_host, key):
        message = (
            f"Trusted {ssh_host}'s SSH host key on first connect: {host_key_fingerprint(key)}. "
            "CookDex will refuse a different key from now on."
        )
        logger.warning(message)
        print(f"[warn] {message} If that isn't the fingerprint ssh-keygen -l shows on the host, stop and check.", flush=True)
    return key


def explain_forwarding_failure(tunnel: Any, config: DBConfig, exc: BaseException) -> None:
    """After the database didn't answer through an open tunnel: raise the reason, when it can be told.

    The database driver only sees its connection close. Asking for the same
    forward once more, over the login already made, gives SSH's own answer.
    """
    if "fatal:" in str(exc).lower():
        return  # the database itself answered
    import paramiko  # type: ignore[import]

    try:
        tunnel._transport.open_channel(
            "direct-tcpip", (config.host, int(config.port)), ("127.0.0.1", 0), timeout=3
        ).close()
    except paramiko.ChannelException as refused:
        if refused.code == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED:
            raise SSHForwardingRefusedError("The SSH host won't forward to the database.") from exc
        if refused.code == paramiko.OPEN_FAILED_CONNECT_FAILED:
            raise DatabasePortClosedError("Nothing answered at the database's address.") from exc
    except Exception:
        return  # no answer, or the login is gone: the driver's own error stands


def describe_connection_error(exc: BaseException, *, ssh: str = "", database: str = "") -> str:
    """Why an SSH or database connection failed, in plain words.

    *ssh* (user@host) and *database* (from DBConfig.describe) name what was
    tried. The reason is read from the exception's class and message, never
    copied from it, so no connection string, password or key text can come
    through. Nothing here imports paramiko or psycopg2.
    """
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    names = {type(e).__name__ for e in chain}
    text = " ".join(str(e) for e in chain).lower()
    via = f" ({ssh})" if ssh else ""

    if names & {"HostKeyChangedError", "BadHostKeyException"}:
        return (
            f"The SSH host's key changed since CookDex first trusted it{via}. If the host was rebuilt, "
            f"remove its line from {_known_hosts_path()} and use \"Find and save over SSH\" again; otherwise don't connect."
        )
    if "PermissionError" in names:
        return f"CookDex can't read the SSH key file{via}. Check it is mounted and readable by the app user."
    if names & {"PasswordRequiredException"} or "private key" in text or "not a valid" in text:
        return f"The SSH key file can't be used{via}: it isn't a private key CookDex can read, or it has a passphrase."
    if names & {"AuthenticationException", "SSHLoginRefusedError"} or ("authentication failed" in text and "password authentication" not in text):
        return f"The SSH host refused the login{via}. Check the user, and that the key is in its authorized_keys."
    if "SSHConnectionDroppedError" in names or "protocol banner" in text:
        return (
            f"The SSH host ended the connection before the login{via}. Newer SSH servers do this for a while after "
            "several refused logins: wait a minute, then try again. If it goes on, check the SSH server's log."
        )
    if "SSHForwardingRefusedError" in names:
        return (
            f"The SSH login worked, but the host won't forward to {database or 'the database'}. Check that its "
            "sshd_config has AllowTcpForwarding yes, and that the key may reach this address: "
            "the setup script's key only reaches localhost:5432."
        )
    if "DatabasePortClosedError" in names:
        return (
            f"The SSH login worked, but nothing answered at {database or 'the database'}. Check the database's address "
            "and port as seen from the SSH host, and that it is running."
        )
    if "SSHHostUnreachableError" in names:
        return f"Couldn't reach the SSH host{via}. Check the address and port, and that it is running."
    if "password authentication failed" in text:
        return f"The database refused the login for {database or 'it'}. Check the user and password."
    if names & {"NoValidConnectionsError", "gaierror", "ConnectionRefusedError", "timeout", "TimeoutError"} or any(
        phrase in text for phrase in ("connection refused", "timed out", "name or service not known", "could not translate host", "no route to host")
    ):
        where = f"the SSH host{via}" if ssh and not database else (database or "the host")
        return f"Couldn't reach {where}. Check the address and port, and that it is running."
    if names & {"BaseSSHTunnelForwarderError", "HandlerSSHTunnelForwarderError"}:
        return (
            f"The SSH tunnel couldn't be opened{via}: the host refused the login, its key changed, "
            "or it didn't answer. Detect says which."
        )
    if database:
        return f"Couldn't connect to {database} ({type(exc).__name__})."
    return f"The SSH connection failed{via} ({type(exc).__name__})."


class DBWrapper:
    """Low-level connection wrapper for parameterised SQL execution.

    Supports PostgreSQL (%s placeholders) and SQLite (? placeholders) via a
    simple translation layer.  SQL can be written with %s and it will be
    converted for SQLite automatically.
    """

    def __init__(self, config: Optional[DBConfig] = None) -> None:
        config = config or db_config()
        if config is None:
            raise RuntimeError("Direct database access isn't set up. Add a connection string in Settings.")
        self.config = config
        self.conn: Any = None
        self.cursor: Any = None
        self._tunnel: Any = None  # sshtunnel.SSHTunnelForwarder, if opened
        self._type: str = config.kind
        self._ph: str = "%s" if self._type == "postgres" else "?"

        if self._type == "postgres":
            try:
                import psycopg2  # type: ignore[import]
            except ImportError as exc:
                raise RuntimeError(
                    "psycopg2 is required for PostgreSQL DB access.  "
                    "Install it with:  pip install 'cookdex[db]'  or  pip install psycopg2-binary"
                ) from exc

            pg_host, pg_port = self._resolve_pg_endpoint()
            try:
                self.conn = psycopg2.connect(
                    host=pg_host,
                    port=pg_port,
                    dbname=config.database,
                    user=config.user,
                    password=config.password,
                    connect_timeout=10,
                )
            except Exception as exc:
                try:
                    if self._tunnel is not None:
                        explain_forwarding_failure(self._tunnel, config, exc)
                finally:
                    self.close()
                raise
            self.conn.autocommit = False
        else:
            import sqlite3  # stdlib
            if not os.path.isfile(config.sqlite_path):
                raise RuntimeError(f"No SQLite database at {config.sqlite_path}.")
            # Callers that run jobs in threads (the deduplicator) share one
            # client behind a lock, so the connection may move between threads.
            self.conn = sqlite3.connect(config.sqlite_path, check_same_thread=False)
            self.conn.create_function("REGEXP", 2, self._sqlite_regexp)

        self.cursor = self.conn.cursor()

    def _resolve_pg_endpoint(self) -> tuple[str, int]:
        """Return (host, port) for PostgreSQL, opening an SSH tunnel if configured."""
        config = self.config
        ssh_host = config.ssh_host
        pg_host = config.host
        pg_port = int(config.port)

        if not ssh_host:
            return pg_host, pg_port

        try:
            tunnel_class = _tunnel_class()
        except ImportError as exc:
            raise RuntimeError(
                "sshtunnel is required for auto SSH tunnel.  "
                "Install it with:  pip install 'cookdex[db]'  or  pip install sshtunnel"
            ) from exc

        ssh_user = config.ssh_user or "root"
        ssh_key = config.ssh_key or "~/.ssh/cookdex_mealie"
        ssh_key = os.path.expanduser(ssh_key)
        if not os.path.isfile(ssh_key) or not os.access(ssh_key, os.R_OK):
            # Try documented Docker mount and entrypoint copy locations
            key_name = os.path.basename(ssh_key)
            for alt_dir in SSH_KEY_DIRS:
                alt = os.path.join(alt_dir, key_name)
                if os.path.isfile(alt) and os.access(alt, os.R_OK):
                    ssh_key = alt
                    break
            else:
                raise PermissionError(f"Can't read the SSH key file {key_name}.")
        host_key = tunnel_host_key(ssh_host)
        print(f"[db] Opening SSH tunnel -> {ssh_user}@{ssh_host} -> {pg_host}:{pg_port}", flush=True)
        print(f"[db] SSH key: {ssh_key} (exists={os.path.isfile(ssh_key)})", flush=True)

        tunnel = tunnel_class(
            ssh_host,
            ssh_username=ssh_user,
            ssh_pkey=ssh_key,
            remote_bind_address=(pg_host, pg_port),
            allow_agent=False,
            host_pkey_directories=[],
            # Refuses a server whose key differs, so the database login
            # can't be handed to someone posing as the Mealie host.
            ssh_host_key=host_key,
            set_keepalive=10,
        )
        tunnel.start()
        self._tunnel = tunnel
        print(f"[db] Tunnel up on localhost:{tunnel.local_bind_port}", flush=True)
        return "127.0.0.1", tunnel.local_bind_port

    # ------------------------------------------------------------------
    # SQLite helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sqlite_regexp(expr: Optional[str], item: Optional[str]) -> bool:
        if not expr or item is None:
            return False
        try:
            # Translate PostgreSQL word-boundary markers (\y) to Python's \b
            py_expr = expr.replace(r"\y", r"\b")
            return bool(re.compile(py_expr, re.IGNORECASE).search(item))
        except re.error:
            return False

    def _translate_sql(self, sql: str) -> str:
        """Convert %s placeholders and PostgreSQL-isms to SQLite syntax."""
        if self._type != "sqlite":
            return sql
        sql = sql.replace("%s", "?")
        sql = re.sub(r"gen_random_uuid\(\)", "lower(hex(randomblob(16)))", sql)
        sql = sql.replace("::uuid", "")
        # Inline literal patterns:  col ~* 'pattern'
        sql = re.sub(r"([\w.]+)\s*~\*\s*'([^']+)'", r"\1 REGEXP '\2'", sql)
        sql = re.sub(r"([\w.]+)\s*!~\*\s*'([^']+)'", r"NOT (\1 REGEXP '\2')", sql)
        # Parameterized patterns:  col ~* ?  (after %s → ? conversion above)
        sql = re.sub(r"([\w.]+)\s*~\*\s*\?", r"\1 REGEXP ?", sql)
        sql = re.sub(r"([\w.]+)\s*!~\*\s*\?", r"NOT (\1 REGEXP ?)", sql)
        return sql

    # ------------------------------------------------------------------
    # Core execution interface
    # ------------------------------------------------------------------

    @property
    def placeholder(self) -> str:
        return self._ph

    def native_id(self, value: Any) -> str:
        """An id in the form this database stores it.

        Mealie keeps UUIDs as native ``uuid`` on PostgreSQL but as 32 hex
        characters without dashes on SQLite, so an id from the API
        (dashed) matches no row there unless it's converted.
        """
        try:
            parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            return str(value)
        return parsed.hex if self._type == "sqlite" else str(parsed)

    def new_id(self) -> str:
        return self.native_id(uuid.uuid4())

    @property
    def rowcount(self) -> int:
        return int(getattr(self.cursor, "rowcount", -1) or 0)

    @contextmanager
    def savepoint(self, name: str = "cookdex_step"):
        """Run a block so its failure undoes only that block.

        On PostgreSQL a failed statement otherwise aborts the whole
        transaction: every later statement fails and the final commit
        quietly rolls back work already counted as done.
        """
        if self._type == "sqlite" and not self.conn.in_transaction:
            # A SAVEPOINT outside a transaction would open one that its
            # RELEASE commits; keep the caller's single transaction instead.
            self.cursor.execute("BEGIN")
        self.cursor.execute(f"SAVEPOINT {name}")
        try:
            yield self
        except BaseException:
            self.cursor.execute(f"ROLLBACK TO SAVEPOINT {name}")
            self.cursor.execute(f"RELEASE SAVEPOINT {name}")
            raise
        self.cursor.execute(f"RELEASE SAVEPOINT {name}")

    def execute(self, sql: str, params: tuple = ()) -> "DBWrapper":
        self.cursor.execute(self._translate_sql(sql), params)
        return self

    def executemany(self, sql: str, params_seq: list[tuple]) -> "DBWrapper":
        self.cursor.executemany(self._translate_sql(sql), params_seq)
        return self

    def fetchone(self) -> Optional[tuple]:
        return self.cursor.fetchone()

    def fetchall(self) -> list[tuple]:
        return self.cursor.fetchall() or []

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def close(self) -> None:
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        try:
            if self._tunnel is not None:
                self._tunnel.stop()
                self._tunnel = None
        except Exception:
            pass

    def __enter__(self) -> "DBWrapper":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()


# ---------------------------------------------------------------------------
# MealieDBClient — high-level operations for cookdex tasks
# ---------------------------------------------------------------------------

class MealieDBClient:
    """High-level Mealie DB client.

    Instantiate and call the needed methods; close() when done.
    Prefer using as a context manager (``with`` block) for automatic cleanup.
    """

    def __init__(self, config: Optional[DBConfig] = None, *, record: bool = True) -> None:
        """*record* keeps why the connection failed (or that it worked) for
        Settings to show; Test DB, which says so itself, passes False."""
        try:
            self._db = DBWrapper(config)
        except Exception as exc:
            if record:
                record_db_problem(connection_failure_reason(exc, config or _config_or_none()))
            raise
        if record:
            record_db_problem("")
        self._links: dict[tuple[str, str], set[str]] = {}

    def _link(self, table: str, column: str, recipe_id: str, target_id: str, *, dry_run: bool) -> bool:
        """Add one recipe link unless it exists. Existing links load once per target."""
        native = self._db.native_id
        recipe_id, target_id = native(recipe_id), native(target_id)
        key = (table, target_id)
        linked = self._links.get(key)
        if linked is None:
            p = self._db.placeholder
            rows = self._db.execute(f"SELECT recipe_id FROM {table} WHERE {column} = {p}", (target_id,)).fetchall()
            linked = self._links[key] = {native(row[0]) for row in rows}
        if recipe_id in linked:
            return False
        if not dry_run:
            p = self._db.placeholder
            self._db.execute(f"INSERT INTO {table} (recipe_id, {column}) VALUES ({p}, {p})", (recipe_id, target_id))
        linked.add(recipe_id)
        return True

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "MealieDBClient":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self._db.commit()
        else:
            self._db.rollback()
        self.close()

    # ------------------------------------------------------------------
    # Group helpers
    # ------------------------------------------------------------------

    def get_group_id(self) -> Optional[str]:
        """Resolve the configured API user's group; never guess from DB order."""
        from .api_client import MealieApiClient
        from .config import resolve_mealie_api_key, resolve_mealie_url

        client = MealieApiClient(resolve_mealie_url(), resolve_mealie_api_key(required=True))
        try:
            user = client.request_json("GET", "/users/self")
        finally:
            client.session.close()
        if not isinstance(user, dict) or not user.get("id"):
            raise RuntimeError("Cannot resolve authenticated Mealie user for Direct DB access.")
        group_id = self.get_group_id_for_api_key(str(user["id"]))
        if not group_id or str(user.get("groupId") or "").replace("-", "") != group_id.replace("-", ""):
            raise RuntimeError("Authenticated Mealie group does not match the connected database.")
        return group_id

    def get_group_id_for_api_key(self, api_user_id: str) -> Optional[str]:
        """Return group_id for the user associated with the API key."""
        row = self._db.execute("SELECT group_id FROM users WHERE id = %s", (self._db.native_id(api_user_id),)).fetchone()
        return str(row[0]) if row else None

    # ------------------------------------------------------------------
    # Recipe quality reads
    # ------------------------------------------------------------------

    def get_recipe_rows(self, group_id: Optional[str] = None) -> list[dict]:
        """Return all recipes with fields needed for gold-medallion scoring.

        Includes tag, category, and tool counts via a single JOIN query —
        orders of magnitude faster than N individual API calls.
        """
        p = self._db.placeholder

        where = f"WHERE r.group_id = {p}" if group_id else ""
        params: tuple = (group_id,) if group_id else ()
        # Time columns differ by version: Mealie 3.29 added the *_seconds
        # columns (and cleared the text), and 3.31 dropped cook_time, moving
        # its values into perform_time. Select each only if it's there.
        recipe_columns = self._table_columns("recipes")
        times = ",\n                ".join(
            f"r.{column}" if column in recipe_columns else f"NULL AS {column}"
            for column in ("cook_time", "prep_time_seconds", "total_time_seconds", "perform_time_seconds")
        )

        # Each related table is aggregated on its own before being joined
        # back, so the engine never materializes the cartesian product of
        # tags x categories x tools x ingredients per recipe. The previous
        # shape joined all four first and de-duplicated with COUNT(DISTINCT),
        # which is correct but grows multiplicatively with a large library.
        sql = f"""
            SELECT
                r.id,
                r.slug,
                r.name,
                r.description,
                r.recipe_yield,
                r.recipe_yield_quantity,
                r.recipe_servings,
                r.prep_time,
                r.total_time,
                r.perform_time,
                {times},
                COALESCE(tag.count_value, 0)  AS tag_count,
                COALESCE(cat.count_value, 0)  AS cat_count,
                COALESCE(tool.count_value, 0) AS tool_count,
                n.calories,
                COALESCE(ing.count_value, 0)  AS parsed_ingredient_count
            FROM recipes r
            LEFT JOIN (
                SELECT recipe_id, COUNT(DISTINCT tag_id) AS count_value
                FROM recipes_to_tags GROUP BY recipe_id
            ) tag  ON r.id = tag.recipe_id
            LEFT JOIN (
                SELECT recipe_id, COUNT(DISTINCT category_id) AS count_value
                FROM recipes_to_categories GROUP BY recipe_id
            ) cat  ON r.id = cat.recipe_id
            LEFT JOIN (
                SELECT recipe_id, COUNT(DISTINCT tool_id) AS count_value
                FROM recipes_to_tools GROUP BY recipe_id
            ) tool ON r.id = tool.recipe_id
            LEFT JOIN (
                SELECT recipe_id, COUNT(DISTINCT id) AS count_value
                FROM recipes_ingredients WHERE food_id IS NOT NULL GROUP BY recipe_id
            ) ing  ON r.id = ing.recipe_id
            LEFT JOIN recipe_nutrition n ON r.id = n.recipe_id
            {where}
        """
        rows = self._db.execute(sql, params).fetchall()
        keys = (
            "id", "slug", "name", "description",
            "recipeYield", "recipeYieldQuantity", "recipeServings",
            "prepTime", "totalTime", "performTime", "cookTime",
            "prepTimeSeconds", "totalTimeSeconds", "performTimeSeconds",
            "tag_count", "cat_count", "tool_count",
            "calories", "parsed_ingredient_count",
        )
        return [dict(zip(keys, row)) for row in rows]

    # ------------------------------------------------------------------
    # Yield bulk update
    # ------------------------------------------------------------------

    def bulk_update_yield(
        self,
        updates: list[dict],
        *,
        group_id: Optional[str] = None,
    ) -> tuple[int, int]:
        """Bulk-update recipe yield fields in a single transaction.

        Each ``update`` dict must contain:
            recipe_id       : str (UUID) — preferred
            OR slug + group_id : str

        And at least one of:
            recipe_yield            : str | None
            recipe_yield_quantity   : float | None
            recipe_servings         : float | None

        Returns (applied, failed).
        """
        applied = 0
        failed = 0
        p = self._db.placeholder

        for u in updates:
            try:
                sets: list[str] = []
                vals: list[Any] = []

                if "recipe_yield" in u:
                    sets.append(f"recipe_yield = {p}")
                    vals.append(u["recipe_yield"])
                if "recipe_yield_quantity" in u:
                    sets.append(f"recipe_yield_quantity = {p}")
                    vals.append(u["recipe_yield_quantity"])
                if "recipe_servings" in u:
                    sets.append(f"recipe_servings = {p}")
                    vals.append(u["recipe_servings"])

                if not sets:
                    continue

                if "recipe_id" in u:
                    vals.append(self._db.native_id(u["recipe_id"]))
                    where = f"id = {p}"
                elif "slug" in u and (group_id or "group_id" in u):
                    gid = u.get("group_id") or group_id
                    vals.extend([u["slug"], self._db.native_id(gid)])
                    where = f"slug = {p} AND group_id = {p}"
                else:
                    raise ValueError(f"update missing recipe_id or slug: {u!r}")

                sql = f"UPDATE recipes SET {', '.join(sets)} WHERE {where}"
                with self._db.savepoint("yield_update"):
                    self._db.execute(sql, tuple(vals))
                    if self._db.rowcount == 0:
                        raise LookupError(f"no recipe matched {u.get('slug') or u.get('recipe_id')}")
                applied += 1

            except Exception as exc:
                print(f"[db_error] yield update failed: {exc}", flush=True)
                failed += 1

        self._db.commit()
        return applied, failed

    # ------------------------------------------------------------------
    # Ensure tag / tool exist (used by future tagger tasks)
    # ------------------------------------------------------------------

    def _slug(self, name: str) -> str:
        """The slug Mealie gives *name* (python-slugify, as Mealie uses)."""
        from .slug_repair import mealie_slug

        return mealie_slug(name)

    def lookup_tag_id(self, name: str, group_id: str) -> Optional[str]:
        """Return tag id for an exact name match (case-insensitive), else None."""
        p = self._db.placeholder
        row = self._db.execute(
            f"SELECT id FROM tags WHERE group_id = {p} AND lower(name) = lower({p}) LIMIT 1",
            (group_id, name),
        ).fetchone()
        return str(row[0]) if row else None

    def lookup_tool_id(self, name: str, group_id: str) -> Optional[str]:
        """Return tool id for an exact name match (case-insensitive), else None."""
        p = self._db.placeholder
        row = self._db.execute(
            f"SELECT id FROM tools WHERE group_id = {p} AND lower(name) = lower({p}) LIMIT 1",
            (group_id, name),
        ).fetchone()
        return str(row[0]) if row else None

    def lookup_category_id(self, name: str, group_id: str) -> Optional[str]:
        """Return category id for an exact name match (case-insensitive), else None."""
        p = self._db.placeholder
        row = self._db.execute(
            f"SELECT id FROM categories WHERE group_id = {p} AND lower(name) = lower({p}) LIMIT 1",
            (group_id, name),
        ).fetchone()
        return str(row[0]) if row else None

    def ensure_tag(self, name: str, group_id: str, *, dry_run: bool = True) -> Optional[str]:
        """Return tag id, creating it if necessary (unless dry_run)."""
        slug = self._slug(name)
        p = self._db.placeholder
        group_id = self._db.native_id(group_id)
        # By slug (what Mealie keeps unique) or by name, so "Crème Brûlée"
        # finds the existing "creme-brulee" instead of adding a twin.
        row = self._db.execute(
            f"SELECT id FROM tags WHERE group_id = {p} AND (slug = {p} OR lower(name) = lower({p})) LIMIT 1",
            (group_id, slug, name),
        ).fetchone()
        if row:
            return str(row[0])
        if dry_run:
            return "dry-run-id"
        new_id = self._db.new_id()
        self._db.execute(
            f"INSERT INTO tags (id, group_id, name, slug) VALUES ({p}, {p}, {p}, {p})",
            (new_id, group_id, name, slug),
        )
        return new_id

    def ensure_tool(self, name: str, group_id: str, *, dry_run: bool = True) -> Optional[str]:
        """Return tool id, creating it if necessary (unless dry_run)."""
        slug = self._slug(name)
        p = self._db.placeholder
        group_id = self._db.native_id(group_id)
        # By slug (what Mealie keeps unique) or by name, so "Crème Brûlée"
        # finds the existing "creme-brulee" instead of adding a twin.
        row = self._db.execute(
            f"SELECT id FROM tools WHERE group_id = {p} AND (slug = {p} OR lower(name) = lower({p})) LIMIT 1",
            (group_id, slug, name),
        ).fetchone()
        if row:
            return str(row[0])
        if dry_run:
            return "dry-run-id"
        new_id = self._db.new_id()
        self._db.execute(
            f"INSERT INTO tools (id, group_id, name, slug, on_hand) VALUES ({p}, {p}, {p}, {p}, FALSE)",
            (new_id, group_id, name, slug),
        )
        return new_id

    def link_tag(self, recipe_id: str, tag_id: str, *, dry_run: bool = True) -> bool:
        """Link a recipe (idempotent). Returns whether the link is new, or would be in a dry run."""
        return self._link("recipes_to_tags", "tag_id", recipe_id, tag_id, dry_run=dry_run)

    # ------------------------------------------------------------------
    # Rule-based tagger queries
    # ------------------------------------------------------------------

    def find_recipe_ids_by_ingredient(
        self,
        group_id: str,
        pattern: str,
        *,
        exclude_pattern: str = "",
        min_matches: int = 1,
    ) -> list[str]:
        """Return recipe IDs where parsed ingredient food names match *pattern*.

        Matching is case-insensitive regex (``~*`` on PostgreSQL; REGEXP on SQLite).
        Patterns may use ``\\y`` for word boundaries (PostgreSQL syntax); these are
        automatically translated to ``\\b`` for SQLite.

        If *exclude_pattern* is given, foods matching it are excluded from the
        matching set first.  *min_matches* sets the minimum number of distinct
        foods that must match before the recipe is included (use 2+ for cuisine
        fingerprinting).
        """
        p = self._db.placeholder
        where_parts = [f"r.group_id = {p}", f"f.name ~* {p}"]
        params: list = [group_id, pattern]
        if exclude_pattern:
            where_parts.append(f"NOT (f.name ~* {p})")
            params.append(exclude_pattern)
        where = " AND ".join(where_parts)
        params.append(min_matches)
        sql = f"""
            SELECT ri.recipe_id
            FROM recipes_ingredients ri
            JOIN recipes r ON r.id = ri.recipe_id
            JOIN ingredient_foods f ON ri.food_id = f.id
            WHERE {where}
            GROUP BY ri.recipe_id
            HAVING COUNT(DISTINCT f.id) >= {p}
        """
        return [str(row[0]) for row in self._db.execute(sql, tuple(params)).fetchall()]

    def find_recipe_ids_by_text(
        self,
        group_id: str,
        pattern: str,
        *,
        match_on: str = "both",
    ) -> list[str]:
        """Return recipe IDs where text fields match *pattern* (case-insensitive).

        ``match_on`` values:
          - ``both`` (default): name OR description
          - ``name``: name only
          - ``description``: description only
        """
        p = self._db.placeholder
        mode = str(match_on or "both").strip().casefold()
        if mode == "name":
            where_text = f"name ~* {p}"
            params: tuple[Any, ...] = (group_id, pattern)
        elif mode == "description":
            where_text = f"description ~* {p}"
            params = (group_id, pattern)
        else:
            where_text = f"(name ~* {p} OR description ~* {p})"
            params = (group_id, pattern, pattern)
        sql = f"""
            SELECT id
            FROM recipes
            WHERE group_id = {p}
              AND {where_text}
        """
        return [str(row[0]) for row in self._db.execute(sql, params).fetchall()]

    def find_recipe_ids_by_instruction(
        self,
        group_id: str,
        pattern: str,
    ) -> list[str]:
        """Return recipe IDs where any instruction step text matches *pattern* (case-insensitive)."""
        p = self._db.placeholder
        sql = f"""
            SELECT DISTINCT inst.recipe_id
            FROM recipe_instructions inst
            JOIN recipes r ON r.id = inst.recipe_id
            WHERE r.group_id = {p}
              AND inst.text ~* {p}
        """
        return [str(row[0]) for row in self._db.execute(sql, (group_id, pattern)).fetchall()]

    def link_tool(self, recipe_id: str, tool_id: str, *, dry_run: bool = True) -> bool:
        """Link a recipe (idempotent). Returns whether the link is new, or would be in a dry run."""
        return self._link("recipes_to_tools", "tool_id", recipe_id, tool_id, dry_run=dry_run)

    def ensure_category(self, name: str, group_id: str, *, dry_run: bool = True) -> Optional[str]:
        """Return category id, creating it if necessary (unless dry_run)."""
        slug = self._slug(name)
        p = self._db.placeholder
        group_id = self._db.native_id(group_id)
        # By slug (what Mealie keeps unique) or by name, so "Crème Brûlée"
        # finds the existing "creme-brulee" instead of adding a twin.
        row = self._db.execute(
            f"SELECT id FROM categories WHERE group_id = {p} AND (slug = {p} OR lower(name) = lower({p})) LIMIT 1",
            (group_id, slug, name),
        ).fetchone()
        if row:
            return str(row[0])
        if dry_run:
            return "dry-run-id"
        new_id = self._db.new_id()
        self._db.execute(
            f"INSERT INTO categories (id, group_id, name, slug) VALUES ({p}, {p}, {p}, {p})",
            (new_id, group_id, name, slug),
        )
        return new_id

    def link_category(self, recipe_id: str, category_id: str, *, dry_run: bool = True) -> bool:
        """Link a recipe (idempotent). Returns whether the link is new, or would be in a dry run."""
        return self._link("recipes_to_categories", "category_id", recipe_id, category_id, dry_run=dry_run)


    # ------------------------------------------------------------------
    # Repair ids older CookDex wrote in the wrong form
    # ------------------------------------------------------------------

    # Tables whose ids CookDex 2026.9.1 created, and every column that points
    # at them (Mealie v3.28's SQLite schema).
    _LEGACY_ID_COLUMNS: list[tuple[str, str]] = [
        ("tags", "id"),
        ("categories", "id"),
        ("tools", "id"),
        ("recipes_to_tags", "tag_id"),
        ("recipes_to_categories", "category_id"),
        ("recipes_to_tools", "tool_id"),
        ("cookbooks_to_tags", "tag_id"),
        ("cookbooks_to_categories", "category_id"),
        ("cookbooks_to_tools", "tool_id"),
        ("plan_rules_to_tags", "tag_id"),
        ("plan_rules_to_categories", "category_id"),
        ("group_to_categories", "category_id"),
        ("households_to_tools", "tool_id"),
    ]

    def repair_legacy_ids(self, *, dry_run: bool = True) -> int:
        """Rewrite hyphenated tag, category and tool ids into the form Mealie uses.

        CookDex 2026.9.1 created missing tags, categories and tools on SQLite
        with dashed UUIDs. Mealie stores 32 hex characters there, so it can't
        find those rows and fails with "already exists" when it tries to add
        them again. PostgreSQL stores real UUIDs and needs nothing. Returns
        how many values were (or, in a dry run, would be) rewritten.
        """
        if self._db._type != "sqlite":
            return 0
        tables = self._existing_tables()
        targets = [(t, c) for t, c in self._LEGACY_ID_COLUMNS if t in tables]
        found = sum(
            int(self._db.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} LIKE '%-%'").fetchone()[0]) for t, c in targets
        )
        if not found or dry_run:
            return found
        try:
            for table, column in targets:
                self._db.execute(f"UPDATE {table} SET {column} = lower(replace({column}, '-', '')) WHERE {column} LIKE '%-%'")
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        return found

    # ------------------------------------------------------------------
    # Recipe deletion (cascade)
    # ------------------------------------------------------------------

    # Rows that reference a recipe's own ingredients or instructions, keyed by
    # (table, column, parent table).  They must go before their parents because
    # Mealie declares these foreign keys without ON DELETE CASCADE.  The
    # substitution and note-link tables were added in Mealie v3.26.
    _GRANDCHILD_TABLES: list[tuple[str, str, str]] = [
        ("recipe_ingredient_ref_link", "instruction_id", "recipe_instructions"),
        ("recipe_note_ref_link", "instruction_id", "recipe_instructions"),
        ("recipes_ingredients_substitutions", "ingredient_id", "recipes_ingredients"),
    ]

    _FK_TABLES: list[tuple[str, str]] = [
        ("api_extras", "recipee_id"),
        ("group_meal_plans", "recipe_id"),
        ("notes", "recipe_id"),
        ("recipe_assets", "recipe_id"),
        ("recipe_instructions", "recipe_id"),
        ("recipe_nutrition", "recipe_id"),
        ("recipe_settings", "recipe_id"),
        ("recipe_share_tokens", "recipe_id"),
        ("recipes_to_categories", "recipe_id"),
        ("recipes_to_tags", "recipe_id"),
        ("recipes_to_tools", "recipe_id"),
        ("shopping_list_recipe_reference", "recipe_id"),
        ("recipe_comments", "recipe_id"),
        ("recipes_ingredients", "recipe_id"),
        ("shopping_list_item_recipe_reference", "recipe_id"),
        ("recipe_timeline_events", "recipe_id"),
        ("users_to_recipes", "recipe_id"),
        ("households_to_recipes", "recipe_id"),
    ]

    # Columns in rows that belong to someone else and merely point at the
    # recipe.  They are nulled rather than deleted: another recipe that uses
    # this one as a sub-recipe keeps its ingredient line.
    _NULLABLE_REFS: list[tuple[str, str]] = [
        ("recipes_ingredients", "referenced_recipe_id"),
        ("users", "owned_recipes_id"),
    ]

    def _table_columns(self, table: str) -> set[str]:
        """Column names of *table* in the connected database (empty if it's missing)."""
        if self._db._type == "sqlite":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                raise ValueError(f"Not a table name: {table!r}")
            rows = self._db.execute(f"PRAGMA table_info({table})").fetchall()
            return {str(row[1]) for row in rows}
        p = self._db.placeholder
        rows = self._db.execute(
            "SELECT column_name FROM information_schema.columns "
            f"WHERE table_schema = current_schema() AND table_name = {p}",
            (table,),
        ).fetchall()
        return {str(row[0]) for row in rows}

    def _existing_tables(self) -> set[str]:
        if self._db._type == "sqlite":
            rows = self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        else:
            rows = self._db.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
            ).fetchall()
        return {str(row[0]) for row in rows}

    def delete_recipe(self, slug: str) -> bool:
        """Delete a recipe and all FK references by slug. Returns True if deleted.

        Tables absent from the connected Mealie version are skipped.  Any other
        failure rolls the whole delete back and is raised, so a recipe is never
        left half-deleted.
        """
        p = self._db.placeholder
        group_id = self.get_group_id()
        row = self._db.execute(f"SELECT id FROM recipes WHERE slug = {p} AND group_id = {p}", (slug, group_id)).fetchone()
        if not row:
            return False
        rid = str(row[0])
        tables = self._existing_tables()
        try:
            if "recipes_ingredients" in tables:
                # Keep the sub-recipe line readable once the link is gone.
                self._db.execute(
                    f"UPDATE recipes_ingredients SET note = "
                    f"(SELECT name FROM recipes WHERE id = {p}) "
                    f"WHERE referenced_recipe_id = {p} AND (note IS NULL OR note = '')",
                    (rid, rid),
                )
            for table, col in self._NULLABLE_REFS:
                if table in tables:
                    self._db.execute(f"UPDATE {table} SET {col} = NULL WHERE {col} = {p}", (rid,))
            for table, col, parent in self._GRANDCHILD_TABLES:
                if table in tables and parent in tables:
                    self._db.execute(
                        f"DELETE FROM {table} WHERE {col} IN "
                        f"(SELECT id FROM {parent} WHERE recipe_id = {p})",
                        (rid,),
                    )
            for table, col in self._FK_TABLES:
                if table in tables:
                    self._db.execute(f"DELETE FROM {table} WHERE {col} = {p}", (rid,))
            self._db.execute(f"DELETE FROM recipes WHERE id = {p}", (rid,))
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        return True


# ---------------------------------------------------------------------------
# Factory / connectivity check
# ---------------------------------------------------------------------------

def _config_or_none() -> Optional[DBConfig]:
    try:
        return db_config()
    except ValueError:
        return None


def connection_failure_reason(exc: BaseException, config: Optional[DBConfig]) -> str:
    """describe_connection_error for *config*, naming the database and SSH host it used."""
    if config is None:
        return describe_connection_error(exc)
    ssh = f"{config.ssh_user or 'root'}@{config.ssh_host}" if config.ssh_host else ""
    return describe_connection_error(exc, ssh=ssh, database=config.describe())


def _db_problem_path() -> str:
    from .config import state_db_path

    return str(state_db_path().parent / "db_problem.json")


def record_db_problem(reason: str) -> None:
    """Remember why the database last couldn't be used ("" once it can), for Settings."""
    import json
    from datetime import datetime, timezone

    path = _db_problem_path()
    try:
        if not reason:
            if os.path.exists(path):
                os.unlink(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        moment = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"reason": reason, "at": moment}, handle)
    except OSError:
        pass  # Settings just won't show it; the run's log still does


def last_db_problem() -> Optional[dict[str, str]]:
    """{"reason", "at"} from the last time a job couldn't use the database, or None."""
    import json

    try:
        with open(_db_problem_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("reason") else None


def db_fallback_warning(exc: BaseException, config: Optional[DBConfig] = None) -> str:
    """The [warn] line a job prints when it carries on through the API instead."""
    reason = connection_failure_reason(exc, config or _config_or_none())
    return f"[warn] Couldn't use the database, so this run used Mealie's API instead: {reason}"


def resolve_db_client() -> Optional[MealieDBClient]:
    """Return a connected MealieDBClient or None if DB is not configured.

    When it is configured but can't be used, the run says so with a [warn]
    line, so it's listed under "Worth a look" rather than quietly slower.
    """
    if not is_db_enabled():
        return None
    try:
        return MealieDBClient()
    except Exception as exc:
        print(db_fallback_warning(exc), flush=True)
        return None
