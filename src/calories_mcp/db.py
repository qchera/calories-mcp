"""The SQLite database: where it lives, how a connection is set up, and schema migrations.

The path comes from `CALORIES_MCP_DB`, by default `~/.local/share/calories-mcp/calories.db`
(outside the repo). Migrations are the numbered files `migrations/NNNN_name.sql`, applied in
order; `PRAGMA user_version` holds the number of the last one applied. Two processes may start
on a new database at once: each migration takes the write lock first and re-reads the version.
"""

import os
import re
import sqlite3
import time
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

DB_ENV = "CALORIES_MCP_DB"
DEFAULT_DB_PATH = Path("~/.local/share/calories-mcp/calories.db")

# How long a connection waits for another one's lock before "database is locked".
BUSY_TIMEOUT_S = 5
# Pause between tries to switch a new database to WAL (that switch does not wait by itself).
_WAL_RETRY_S = 0.05

_MIGRATION_NAME = re.compile(r"([0-9]{4})_[a-z0-9_]+\.sql")


def db_path() -> Path:
    """The database file: `$CALORIES_MCP_DB` if set and non-empty, else the default."""
    return Path(os.environ.get(DB_ENV) or DEFAULT_DB_PATH).expanduser()


def private_dir(path: Path) -> bool:
    """Create the directory `path` (and its parents) with mode 700; True if this call created it.

    False if something already exists at `path`: it is left as it is (maybe another process
    created it a moment ago, maybe the owner chose it), and it may not even be a directory.
    """
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        return False
    path.chmod(0o700)  # mkdir's mode is masked by umask.
    return True


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the database (creating its directory, mode 700, if missing) and set it up.

    Foreign keys are on, the journal is WAL, rows come back as `sqlite3.Row`, and a locked
    database is waited for up to `BUSY_TIMEOUT_S`.
    """
    path = path or db_path()
    private_dir(path.parent)
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _use_wal(conn)
    return conn


def connect_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing database read-only (`mode=ro`): no directory, migration or WAL switch,
    and no write can succeed. Rows come back as `sqlite3.Row`; a lock is waited for up to
    `BUSY_TIMEOUT_S`."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    return conn


def _use_wal(conn: sqlite3.Connection) -> None:
    """Switch the journal to WAL, retrying while another connection holds the write lock.

    Changing the journal mode fails with "database is locked" at once, without the busy
    timeout, if another process is writing (e.g. migrating the same new file). So it is
    retried every `_WAL_RETRY_S` until `BUSY_TIMEOUT_S` has passed, then the error is raised.
    """
    if conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
        return
    deadline = time.monotonic() + BUSY_TIMEOUT_S
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            if "database is locked" not in str(error) or time.monotonic() >= deadline:
                raise
        time.sleep(_WAL_RETRY_S)


def migrations() -> list[tuple[int, Traversable]]:
    """The packaged migration files as (version, file), sorted; versions must be 1, 2, 3…

    Every `*.sql` file must be named `NNNN_lowercase_name.sql`; other entries are ignored.
    """
    found = []
    for entry in files("calories_mcp").joinpath("migrations").iterdir():
        if not entry.name.endswith(".sql"):
            continue
        match = _MIGRATION_NAME.fullmatch(entry.name)
        if not match:
            raise RuntimeError(f"Migration {entry.name} must be named NNNN_lowercase_name.sql")
        found.append((int(match.group(1)), entry))
    found.sort(key=lambda item: item[0])
    versions = [version for version, _ in found]
    if versions != list(range(1, len(found) + 1)):
        raise RuntimeError(f"Migration numbers must run 1, 2, 3… without gaps, got {versions}")
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _statements(sql: str) -> list[str]:
    """Split a script into single statements (a trigger body's `;` does not end one)."""
    statements, pending = [], ""
    for piece in sql.split(";"):
        pending += piece + ";"
        if sqlite3.complete_statement(pending):
            statements.append(pending)
            pending = ""
    if pending.strip(" \t\n;"):
        statements.append(pending)  # Unfinished statement: let SQLite report the error.
    return statements


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every migration newer than `PRAGMA user_version`, each in its own transaction.

    Each transaction starts with `BEGIN IMMEDIATE` (the write lock) and re-reads the version
    inside it, so a migration another process applied meanwhile is not applied twice. Returns
    the schema version after migrating. Re-running on an up-to-date database is a no-op.
    """
    known = migrations()
    current = schema_version(conn)  # Read without the lock: an up-to-date database skips it.
    while True:
        if current > len(known):
            raise RuntimeError(f"Database schema {current} is newer than this code ({len(known)})")
        if current == len(known):
            return current
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = schema_version(conn)
            if current < len(known):
                version, migration = known[current]
                # Statement by statement: executescript would COMMIT the open transaction first.
                for statement in _statements(migration.read_text(encoding="utf-8")):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version}")
                current = version
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
