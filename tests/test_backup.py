"""The daily backup (B3, D15): a consistent, standalone, checked copy with Kyiv-dated rotation.
Temporary databases with synthetic foods only."""

import hashlib
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from helpers import NOW, TODAY, log, save_food

from calories_mcp import backup, dates, db, diary


def tables(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    """Every user table's rows, in rowid/key order."""
    names = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    return {
        name: [tuple(row) for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY 1, 2')]
        for name in names
    }


def open_copy(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def fingerprint(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


@pytest.fixture
def diary_db(conn, tmp_db):
    """The test database with two synthetic foods and three entries today."""
    granola = save_food(conn, name="гранола синтетична")["id"]
    yogurt = save_food(conn, name="йогурт синтетичний", kcal=63.3, protein=4.7, fat=2.0)["id"]
    log(conn, {"food_id": granola, "grams": 55}, {"food_id": yogurt, "grams": 180})
    log(conn, {"food_id": yogurt, "grams": 91.5})
    return tmp_db


@pytest.fixture
def backups(tmp_path) -> Path:
    return tmp_path / "backups"


def test_the_copy_holds_the_same_diary_and_schema(conn, diary_db, backups):
    final, removed = backup.make_backup(diary_db, backups, day=TODAY)

    assert final == backups / "calories-2026-12-13.db"
    assert removed == []
    with closing(open_copy(final)) as copy:
        assert diary.get_day(copy, TODAY) == diary.get_day(conn, TODAY)
        assert len(diary.get_day(copy, TODAY)["entries"]) == 3
        assert tables(copy) == tables(conn)
        assert db.schema_version(copy) == db.schema_version(conn) == len(db.migrations())


def test_the_copy_is_a_checked_standalone_file(diary_db, backups):
    """journal_mode DELETE (header bytes 18-19 = 1, not WAL's 2): no -wal needed next to it."""
    final, _ = backup.make_backup(diary_db, backups, day=TODAY)

    header = final.read_bytes()[:100]
    assert header[18:20] == b"\x01\x01"
    assert sorted(path.name for path in backups.iterdir()) == [final.name]
    with closing(open_copy(final)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_a_copy_during_an_open_write_transaction_is_the_committed_state(conn, diary_db, backups):
    """The server may be writing: committed pages still only in the WAL are in the copy, the
    open transaction's rows are not."""
    conn.execute("PRAGMA wal_autocheckpoint = 0")  # keep the committed rows in the WAL only
    food = save_food(conn, name="кефір синтетичний", kcal=40.0)["id"]
    log(conn, {"food_id": food, "grams": 250})
    committed = diary.get_day(conn, TODAY)
    assert Path(f"{diary_db}-wal").stat().st_size > 0

    with closing(sqlite3.connect(diary_db, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("DELETE FROM entries")
        writer.execute(
            "INSERT INTO foods (name, kcal, source) VALUES ('незбережений продукт', 1, 'label')"
        )
        final, _ = backup.make_backup(diary_db, backups, day=TODAY)
        writer.execute("ROLLBACK")

    with closing(open_copy(final)) as copy:
        assert diary.get_day(copy, TODAY) == committed
        assert len(committed["entries"]) == 4
        names = [row[0] for row in copy.execute("SELECT name FROM foods")]
        assert "незбережений продукт" not in names
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_the_source_is_not_modified_or_migrated(tmp_path, backups):
    """A database at schema version 1 stays at 1 (no migration), byte for byte, same mtime, and
    keeps its journal mode."""
    source = tmp_path / "old.db"
    with closing(sqlite3.connect(source)) as old:
        old.execute("CREATE TABLE foods (id INTEGER PRIMARY KEY, name TEXT)")
        old.execute("INSERT INTO foods (name) VALUES ('синтетика')")
        old.execute("PRAGMA user_version = 1")
        old.commit()
    before = fingerprint(source)

    final, _ = backup.make_backup(source, backups, day=TODAY)

    assert fingerprint(source) == before
    for path in (source, final):
        with closing(open_copy(path)) as check:
            assert db.schema_version(check) == 1
            assert check.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_the_live_wal_database_file_is_not_written(conn, diary_db, backups):
    """No checkpoint into the source: its main file is unchanged while committed rows sit in the
    WAL (a read-write connection's close would have checkpointed them)."""
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    log(conn, {"food_id": 1, "grams": 10})
    before = fingerprint(diary_db)

    backup.make_backup(diary_db, backups, day=TODAY)

    assert fingerprint(diary_db) == before
    assert db.schema_version(conn) == len(db.migrations())


def test_file_mode_600_and_new_directory_mode_700(diary_db, backups):
    final, _ = backup.make_backup(diary_db, backups, day=TODAY)

    assert stat.S_IMODE(final.stat().st_mode) == 0o600
    assert stat.S_IMODE(backups.stat().st_mode) == 0o700


def test_the_file_is_named_by_the_kyiv_date(diary_db, monkeypatch):
    """22:30 UTC on 12 December is 00:30 on 13 December in Kyiv: the 13th's file."""
    late = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)
    monkeypatch.setattr(dates, "now_kyiv", lambda: late.astimezone(dates.KYIV))

    backup.main([])

    assert [path.name for path in (diary_db.parent / "backups").iterdir()] == [
        "calories-2026-12-13.db"
    ]


def test_a_second_run_on_the_same_day_replaces_that_days_file(conn, diary_db, backups):
    first, _ = backup.make_backup(diary_db, backups, day=TODAY)
    log(conn, {"food_id": 1, "grams": 33})

    second, removed = backup.make_backup(diary_db, backups, day=TODAY)

    assert second == first
    assert removed == []
    assert sorted(path.name for path in backups.iterdir()) == [first.name]
    with closing(open_copy(second)) as copy:
        assert len(diary.get_day(copy, TODAY)["entries"]) == 4


FOREIGN = [
    "notes.txt",
    "calories.db",
    "calories-2026-13-45.db",  # not a real date
    "calories-2026-01-01.db.bak",
    "calories-2026-01-1.db",
    "Calories-2026-01-02.db",
    ".calories-2026-01-03.db.x.tmp",
]


def test_rotation_keeps_the_14_newest_and_never_touches_other_files(diary_db, backups):
    backups.mkdir()
    old_days = [TODAY - timedelta(days=n) for n in range(1, 21)]  # 20 older daily files
    for day in old_days:
        (backups / backup.backup_name(day)).write_bytes(b"old")
    for name in FOREIGN:
        (backups / name).write_text("foreign")
    (backups / "calories-2026-01-04.db").mkdir()  # a directory with a daily name
    (backups / "calories-2026-01-05.db").symlink_to(diary_db)  # a link with a daily name

    _, removed = backup.make_backup(diary_db, backups, day=TODAY)

    kept = sorted(
        path.name
        for path in backups.iterdir()
        if path.is_file() and not path.is_symlink() and path.name not in FOREIGN
    )
    expected = sorted(backup.backup_name(day) for day in [TODAY, *old_days[:13]])
    assert kept == expected
    assert sorted(path.name for path in removed) == sorted(
        backup.backup_name(day) for day in old_days[13:]
    )
    for name in FOREIGN:
        assert (backups / name).read_text() == "foreign"
    assert (backups / "calories-2026-01-04.db").is_dir()
    assert (backups / "calories-2026-01-05.db").is_symlink()
    assert diary_db.exists()


def test_rotation_never_removes_the_file_just_written(diary_db, backups):
    """Misdated newer files (a wrong clock earlier) must not push today's copy out."""
    backups.mkdir()
    for n in range(1, 4):
        (backups / backup.backup_name(TODAY + timedelta(days=n))).write_bytes(b"future")

    final, removed = backup.make_backup(diary_db, backups, keep=1, day=TODAY)

    assert final.exists()
    assert len(removed) == 2
    assert sorted(path.name for path in backups.iterdir()) == sorted(
        [final.name, backup.backup_name(TODAY + timedelta(days=3))]
    )


def test_a_missing_source_fails_and_creates_nothing(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent" / "calories.db"
    monkeypatch.setenv(db.DB_ENV, str(missing))

    with pytest.raises(SystemExit) as exit_info:
        backup.main([])

    assert exit_info.value.code != 0
    assert "database file not found" in capsys.readouterr().err
    assert not missing.parent.exists()
    assert list(tmp_path.iterdir()) == []


def test_a_failed_integrity_check_leaves_no_file(tmp_path, monkeypatch, capsys):
    """An index that no longer matches its table: the copy fails the check, nothing is kept."""
    source = tmp_path / "broken.db"
    with closing(sqlite3.connect(source)) as broken:
        broken.execute("CREATE TABLE t (x TEXT)")
        broken.execute("CREATE INDEX i ON t (x)")
        broken.executemany("INSERT INTO t VALUES (?)", [(f"v{n}",) for n in range(200)])
        broken.commit()
        broken.execute("PRAGMA writable_schema = ON")
        broken.execute(
            "UPDATE sqlite_master SET sql = 'CREATE INDEX i ON t (x DESC)' WHERE name = 'i'"
        )
        broken.commit()
    monkeypatch.setenv(db.DB_ENV, str(source))

    with pytest.raises(SystemExit) as exit_info:
        backup.main([])

    assert exit_info.value.code != 0
    assert "integrity check of the copy failed" in capsys.readouterr().err
    assert list((tmp_path / "backups").iterdir()) == []


def test_main_logs_name_size_and_removed_count_but_no_diary_content(diary_db, monkeypatch, capsys):
    monkeypatch.setattr(dates, "now_kyiv", lambda: NOW.astimezone(dates.KYIV))
    backups = diary_db.parent / "backups"
    backups.mkdir()
    for n in range(1, 16):
        (backups / backup.backup_name(TODAY - timedelta(days=n))).write_bytes(b"old")

    backup.main(["--dir", str(backups)])

    out = capsys.readouterr()
    assert out.out == ""
    size = (backups / "calories-2026-12-13.db").stat().st_size
    assert f"calories-2026-12-13.db ({size} bytes)" in out.err
    assert "removed 2 old backup(s)" in out.err
    for secret in ("гранола", "йогурт", "синтетич"):
        assert secret not in out.err.lower()


def test_keep_and_default_directory_come_from_the_command_line(diary_db, monkeypatch, tmp_path):
    monkeypatch.setattr(dates, "now_kyiv", lambda: NOW.astimezone(dates.KYIV))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for n in range(1, 5):
        (elsewhere / backup.backup_name(TODAY - timedelta(days=n))).write_bytes(b"old")

    backup.main(["--dir", str(elsewhere), "--keep", "2"])

    assert sorted(path.name for path in elsewhere.iterdir()) == [
        "calories-2026-12-12.db",
        "calories-2026-12-13.db",
    ]
    assert not (diary_db.parent / "backups").exists()
    assert backup.default_backup_dir(Path("/data/calories.db")) == Path("/data/backups")


@pytest.mark.parametrize("keep", ["0", "-1", "x"])
def test_keep_must_be_a_positive_number(keep):
    with pytest.raises(SystemExit) as exit_info:
        backup.main(["--keep", keep])

    assert exit_info.value.code == 2


def test_backup_names_are_kyiv_iso_dates():
    assert backup.backup_name(date(2026, 1, 2)) == "calories-2026-01-02.db"


def test_the_source_is_opened_read_only(diary_db, backups, monkeypatch):
    """`mode=ro`: a read-write connection, closed last, would checkpoint the WAL into the
    source file."""
    opened = []
    real_connect = sqlite3.connect

    def connect(database, *args, **kwargs):
        opened.append((str(database), kwargs.get("uri", False)))
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)

    backup.make_backup(diary_db, backups, day=TODAY)

    sources = [name for name, _ in opened if Path(name.split("?")[0]).name == diary_db.name]
    assert opened[0] == (f"{diary_db.resolve().as_uri()}?mode=ro", True)
    assert sources == [opened[0][0]]


def test_a_backup_never_overwrites_the_database_itself(tmp_path):
    source = tmp_path / "calories-2026-12-13.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE t (x)")
    before = fingerprint(source)

    with pytest.raises(backup.BackupError, match="overwrite the database"):
        backup.make_backup(source, tmp_path, day=TODAY)

    assert fingerprint(source) == before
    assert sorted(path.name for path in tmp_path.iterdir()) == [source.name]
