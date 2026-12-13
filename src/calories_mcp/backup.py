"""Daily database backup (B3, D15): `calories-mcp-backup` copies the live database and rotates.

The source is the database the server uses (`CALORIES_MCP_DB`, `db.db_path()`), opened
read-only (`mode=ro`): no migration, no WAL switch, no checkpoint, so the source file itself is
never written. A read-only connection to a WAL database may leave empty `-wal`/`-shm` files next
to it if none were there; the next read-write connection reuses and removes them.

The copy is made with SQLite's online backup API (`sqlite3.Connection.backup`, the same engine
as `sqlite3 .backup`): one step, under a read transaction, so it is the last committed state even
while the server writes; uncommitted changes are not in it. Then the copy is switched to
`journal_mode=DELETE` (a standalone file, no `-wal` needed), checked with
`PRAGMA integrity_check`, and atomically renamed to `calories-YYYY-MM-DD.db` (the Kyiv date) in
the backup directory. A second run on the same day replaces that day's file.

Modes: the backup file is 600; the backup directory, if this run creates it, 700 (an existing
one is left as it is).

Rotation keeps the newest `--keep` (at least 1) daily backups: regular files, not links, named
exactly `calories-YYYY-MM-DD.db` with a real date (not `2026-13-45`), newest by name. Any other
entry in the directory is never touched, nor is the file just written, even if misdated files
sort after it.

Logs go to stderr: file name, size and how many old copies were removed. Never diary content.
"""

import argparse
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path

from calories_mcp import dates, db

PROG = "calories-mcp-backup"
DEFAULT_KEEP = 14
BACKUP_DIR_NAME = "backups"
_BACKUP_NAME = re.compile(r"calories-([0-9]{4}-[0-9]{2}-[0-9]{2})\.db")


class BackupError(Exception):
    """The backup was not made; the message says why (a path at most, never diary content)."""


def backup_name(day: date) -> str:
    return f"calories-{day.isoformat()}.db"


def default_backup_dir(source: Path) -> Path:
    """`<directory of the database>/backups`: on the VPS `/data/backups`, i.e. the host's
    `/var/lib/calories-mcp/backups`."""
    return source.parent / BACKUP_DIR_NAME


def _make_dir(path: Path) -> None:
    """The backup directory, created if missing (modes: module docstring)."""
    if not db.private_dir(path) and not path.is_dir():
        raise BackupError(f"backup path is not a directory: {path}")


def _copy(source: Path, target: Path) -> None:
    """Copy `source` into the (empty) file `target` and make it a checked, standalone db."""
    uri = f"{source.resolve().as_uri()}?mode=ro"
    with (
        closing(sqlite3.connect(uri, uri=True, timeout=db.BUSY_TIMEOUT_S)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)
        mode = dst.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
        if mode != "delete":
            raise BackupError(f"the copy is in journal mode {mode!r}, not 'delete'")
        result = [row[0] for row in dst.execute("PRAGMA integrity_check")]
        if result != ["ok"]:
            raise BackupError(f"integrity check of the copy failed ({len(result)} problem(s))")


def _is_daily(entry: Path) -> bool:
    """A daily backup as the rotation rules (module docstring) define it."""
    match = _BACKUP_NAME.fullmatch(entry.name)
    if not match or entry.is_symlink() or not entry.is_file():
        return False
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return False
    return True


def rotate(directory: Path, keep: int, protect: Path) -> list[Path]:
    """Delete all but the newest `keep` daily backups in `directory`, never `protect` (the file
    just written); return what was removed. Rules: module docstring."""
    daily = sorted(
        (entry for entry in directory.iterdir() if _is_daily(entry)),
        key=lambda path: path.name,
        reverse=True,
    )
    removed = [old for old in daily[keep:] if old != protect]
    for old in removed:
        old.unlink()
    return removed


def make_backup(
    source: Path, directory: Path, keep: int = DEFAULT_KEEP, day: date | None = None
) -> tuple[Path, list[Path]]:
    """Back up `source` into `directory` as `calories-<day>.db` (default: today in Kyiv), then
    rotate. Returns (the backup file, the removed old ones). BackupError if no backup was made;
    then nothing is left behind (no temp file, no directory if the source is missing)."""
    # Also checked by `--keep` (exit 2, argparse): this guard is for library callers.
    if keep < 1:
        raise BackupError("keep must be at least 1")
    if not source.is_file():
        raise BackupError(f"database file not found: {source}")
    day = day or dates.today()
    final = directory / backup_name(day)
    if final.resolve() == source.resolve():
        raise BackupError(f"the backup would overwrite the database itself: {source}")
    _make_dir(directory)
    # mkstemp creates the file with mode 600; SQLite accepts an empty file as a new database.
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=f".{final.name}.", suffix=".tmp")
    os.close(handle)
    temp = Path(temp_name)
    try:
        _copy(source, temp)
        os.replace(temp, final)
    except BaseException:
        temp.unlink(missing_ok=True)
        Path(f"{temp}-journal").unlink(missing_ok=True)
        raise
    return final, rotate(directory, keep, protect=final)


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: list[str] | None = None) -> None:
    """`calories-mcp-backup [--dir DIR] [--keep N]`. Exits 1 with a message on stderr if the
    backup was not made."""
    parser = argparse.ArgumentParser(
        prog=PROG, description="Back up the calories-mcp database (CALORIES_MCP_DB) and rotate."
    )
    parser.add_argument(
        "--dir", type=Path, help="backup directory (default: <database directory>/backups)"
    )
    parser.add_argument(
        "--keep",
        type=_positive,
        default=DEFAULT_KEEP,
        help=f"how many daily backups to keep (default: {DEFAULT_KEEP})",
    )
    args = parser.parse_args(argv)
    source = db.db_path()
    directory = args.dir.expanduser() if args.dir else default_backup_dir(source)
    try:
        final, removed = make_backup(source, directory, args.keep)
    except (BackupError, sqlite3.Error, OSError) as error:
        print(f"{PROG}: backup failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    size = final.stat().st_size
    print(
        f"{PROG}: wrote {final.name} ({size} bytes) in {directory}; "
        f"removed {len(removed)} old backup(s)",
        file=sys.stderr,
    )
