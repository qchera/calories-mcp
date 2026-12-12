"""The SQLite database: where it lives, how a connection is set up, and schema migrations.

The path comes from `CALORIES_MCP_DB`, by default `~/.local/share/calories-mcp/calories.db`
(outside the repo). Migrations are the numbered files `migrations/NNNN_name.sql`, applied in
order; `PRAGMA user_version` holds the number of the last one applied.
"""

import os
import re
import sqlite3
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

DB_ENV = "CALORIES_MCP_DB"
DEFAULT_DB_PATH = Path("~/.local/share/calories-mcp/calories.db")

_MIGRATION_NAME = re.compile(r"([0-9]{4})_[a-z0-9_]+\.sql")


def db_path() -> Path:
    """The database file: `$CALORIES_MCP_DB` if set and non-empty, else the default."""
    return Path(os.environ.get(DB_ENV) or DEFAULT_DB_PATH).expanduser()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the database (creating its directory, mode 700, if missing) and set it up.

    Foreign keys are on, the journal is WAL, and rows come back as `sqlite3.Row`.
    """
    path = path or db_path()
    if not path.parent.exists():
        path.parent.mkdir(mode=0o700, parents=True)
        path.parent.chmod(0o700)  # mkdir's mode is masked by the umask
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def migrations() -> list[tuple[int, Traversable]]:
    """The packaged migration files as (version, file), sorted; versions must be 1, 2, 3…"""
    found = []
    for entry in files("calories_mcp").joinpath("migrations").iterdir():
        match = _MIGRATION_NAME.fullmatch(entry.name)
        if match:
            found.append((int(match.group(1)), entry))
    found.sort(key=lambda item: item[0])
    versions = [version for version, _ in found]
    if versions != list(range(1, len(found) + 1)):
        raise RuntimeError(f"Migration numbers must run 1, 2, 3… without gaps, got {versions}")
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every migration newer than `PRAGMA user_version`, each in its own transaction.

    Returns the schema version after migrating. Re-running on an up-to-date database is a no-op.
    """
    current = schema_version(conn)
    known = migrations()
    if current > len(known):
        raise RuntimeError(f"Database schema {current} is newer than this code ({len(known)})")
    for version, migration in known:
        if version <= current:
            continue
        sql = migration.read_text(encoding="utf-8")
        try:
            # executescript commits any pending transaction first, then runs the script as is.
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = version
    return current
