"""SQLite schema and migrations, on a temporary database file (no network)."""

import sqlite3
import stat
import threading
from pathlib import Path

import pytest

from calories_mcp import db, library
from calories_mcp.text import normalize_barcode, normalize_key

TABLES = {"foods", "food_aliases", "recipes", "recipe_items", "entries"}
LATEST = len(db.migrations())


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "calories.db")
    db.migrate(connection)
    yield connection
    connection.close()


def add_food(conn, name="Гранола Axa", **columns) -> int:
    values = {"name": name, "source": "label", **columns}
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with conn:
        cursor = conn.execute(
            f"INSERT INTO foods ({names}) VALUES ({marks})", list(values.values())
        )
    return cursor.lastrowid


def add_recipe(conn, name="Капеліні з фаршем", portions=4.0, cooked_weight_g=None) -> int:
    with conn:
        cursor = conn.execute(
            "INSERT INTO recipes (name, name_key, portions, cooked_weight_g) VALUES (?, ?, ?, ?)",
            (name, normalize_key(name), portions, cooked_weight_g),
        )
    return cursor.lastrowid


def add_entry(conn, food_id=None, recipe_id=None, grams=100.0, portions=None, **columns) -> int:
    values = {
        "eaten_on": "2026-12-13",
        "eaten_at": "2026-12-13T08:30:00+02:00",
        "food_id": food_id,
        "recipe_id": recipe_id,
        "grams": grams,
        "portions": portions,
        "name_snapshot": "x",
        **columns,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with conn:
        cursor = conn.execute(
            f"INSERT INTO entries ({names}) VALUES ({marks})", list(values.values())
        )
    return cursor.lastrowid


def table_names(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
    return {row["name"] for row in rows}


def test_migrate_from_scratch_creates_tables_and_sets_version(tmp_path):
    conn = db.connect(tmp_path / "calories.db")
    assert table_names(conn) == set()
    assert db.schema_version(conn) == 0

    assert db.migrate(conn) == LATEST

    assert table_names(conn) == TABLES
    assert db.schema_version(conn) == LATEST


def test_migrate_again_is_a_no_op(conn):
    food_id = add_food(conn)
    schema_before = conn.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall()

    assert db.migrate(conn) == LATEST

    assert db.schema_version(conn) == LATEST
    assert conn.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall() == schema_before
    assert conn.execute("SELECT id FROM foods").fetchall()[0]["id"] == food_id


def test_migrate_refuses_a_newer_database(tmp_path):
    conn = db.connect(tmp_path / "calories.db")
    conn.execute("PRAGMA user_version = 99")

    with pytest.raises(RuntimeError, match="newer"):
        db.migrate(conn)


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "calories.db")
    broken = tmp_path / "0001_broken.sql"
    broken.write_text("CREATE TABLE half_done (id INTEGER);\nNOT VALID SQL;\n")
    monkeypatch.setattr(db, "migrations", lambda: [(1, broken)])

    with pytest.raises(sqlite3.Error):
        db.migrate(conn)

    assert table_names(conn) == set()
    assert db.schema_version(conn) == 0
    assert not conn.in_transaction


def test_migrations_are_packaged_in_order():
    assert [v for v, _ in db.migrations()] == [1, 2]


def migrate_to(conn, monkeypatch, version):
    """Apply the packaged migrations up to `version` only: a database of an older release."""
    older = db.migrations()[:version]
    with monkeypatch.context() as patch:
        patch.setattr(db, "migrations", lambda: older)
        db.migrate(conn)


@pytest.mark.parametrize(
    ("stored", "canonical"),
    [
        ("4 820237 692566", "4820237692566"),
        ("4820237-692566", "4820237692566"),
        ("012345678905", "0012345678905"),
        ("0 12345 67890 5", "0012345678905"),
        ("96385074", "96385074"),
        ("4820237692566", "4820237692566"),
        ("abcdefghijkl", "abcdefghijkl"),
    ],
)
def test_migration_0002_rewrites_barcodes_to_the_canonical_form(
    tmp_path, monkeypatch, stored, canonical
):
    """Rows saved before the canonical form (digit groups, 12-digit UPC-A) are rewritten to
    what `normalize_barcode()` gives, so `find_food` by the typed code finds them."""
    conn = db.connect(tmp_path / "calories.db")
    migrate_to(conn, monkeypatch, 1)
    food_id = add_food(conn, barcode=stored)

    assert db.migrate(conn) == LATEST

    assert normalize_barcode(stored) == canonical
    row = conn.execute("SELECT barcode FROM foods WHERE id = ?", (food_id,)).fetchone()
    assert row["barcode"] == canonical
    assert [food["id"] for food in library.find_food(conn, barcode=stored)] == [food_id]


def test_migration_0002_with_a_duplicate_fails_and_stays_at_version_1(tmp_path, monkeypatch):
    """Two rows that collapse to one canonical barcode break UNIQUE: migrate() fails loudly
    and rolls the whole migration back."""
    conn = db.connect(tmp_path / "calories.db")
    migrate_to(conn, monkeypatch, 1)
    add_food(conn, name="a", barcode="0012345678905")
    add_food(conn, name="b", barcode="012345678905")

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.migrate(conn)

    assert db.schema_version(conn) == 1
    assert not conn.in_transaction
    barcodes = {row["barcode"] for row in conn.execute("SELECT barcode FROM foods")}
    assert barcodes == {"0012345678905", "012345678905"}


def test_connection_settings(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert isinstance(conn.execute("SELECT 1 AS one").fetchone(), sqlite3.Row)


def test_entry_with_unknown_food_fails(conn):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        add_entry(conn, food_id=999)


def test_food_used_by_an_entry_cannot_be_deleted(conn):
    food_id = add_food(conn)
    add_entry(conn, food_id=food_id)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), conn:
        conn.execute("DELETE FROM foods WHERE id = ?", (food_id,))


def test_deleting_a_food_deletes_its_aliases(conn):
    food_id = add_food(conn)
    with conn:
        conn.execute("INSERT INTO food_aliases (food_id, alias) VALUES (?, 'гранола')", (food_id,))
        conn.execute("DELETE FROM foods WHERE id = ?", (food_id,))

    assert conn.execute("SELECT count(*) FROM food_aliases").fetchone()[0] == 0


@pytest.mark.parametrize("both", [True, False], ids=["both", "neither"])
def test_entry_needs_exactly_one_of_food_and_recipe(conn, both):
    ids = {"food_id": add_food(conn), "recipe_id": add_recipe(conn)} if both else {}

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_entry(conn, **ids)


@pytest.mark.parametrize(
    ("grams", "portions"), [(None, None), (100.0, 1.0), (0.0, None), (None, -0.5)]
)
def test_entry_needs_exactly_one_positive_amount(conn, grams, portions):
    food_id = add_food(conn)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_entry(conn, food_id=food_id, grams=grams, portions=portions)


def test_entry_by_portion_of_a_recipe(conn):
    recipe_id = add_recipe(conn)

    add_entry(conn, recipe_id=recipe_id, grams=None, portions=0.5)

    assert conn.execute("SELECT portions FROM entries").fetchone()["portions"] == 0.5


def test_recipe_without_portions_or_cooked_weight_fails(conn):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_recipe(conn, portions=None, cooked_weight_g=None)


def test_recipe_with_cooked_weight_only(conn):
    add_recipe(conn, portions=None, cooked_weight_g=850.0)


def test_unknown_source_fails(conn):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_food(conn, source="guess")


def test_barcode_is_unique_but_optional(conn):
    add_food(conn, "No barcode 1")
    add_food(conn, "No barcode 2")
    add_food(conn, "Axa", barcode="6408430000043")

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        add_food(conn, "Axa again", barcode="6408430000043")


def test_null_macros_stay_null(conn):
    food_id = add_food(conn, kcal=424.0)

    row = conn.execute("SELECT * FROM foods WHERE id = ?", (food_id,)).fetchone()

    assert row["kcal"] == 424.0
    assert (row["protein"], row["fat"], row["carbs"], row["serving_g"]) == (None,) * 4
    assert row["verified"] == 0
    assert row["created_at"].endswith("Z")


@pytest.mark.parametrize("column", ["kcal", "protein", "fat", "carbs"])
def test_entry_snapshot_macros_cannot_be_negative(conn, column):
    food_id = add_food(conn)
    add_entry(conn, food_id=food_id, **{column: 0.0})

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_entry(conn, food_id=food_id, **{column: -1.0})


@pytest.mark.parametrize(
    "eaten_at",
    [
        "2026-12-13",
        "2026-12-13 08:30:00+02:00",
        "2026-12-13T08:30:00Z",
        "2026-12-13T08:30+02:00",
        "2026-12-13T08:30:00.123+02:00",
        "2026-12-13T08:30:00+0200",
    ],
)
def test_entry_eaten_at_must_be_a_time_with_offset(conn, eaten_at):
    food_id = add_food(conn)

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_entry(conn, food_id=food_id, eaten_at=eaten_at)


@pytest.mark.parametrize("eaten_at", ["2026-12-13T00:30:00+02:00", "2026-06-01T23:59:59-04:00"])
def test_entry_eaten_at_accepts_a_time_with_offset(conn, eaten_at):
    add_entry(conn, food_id=add_food(conn), eaten_at=eaten_at)


def test_recipe_names_collide_after_normalize_key(conn):
    add_recipe(conn, "Борщ")

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        add_recipe(conn, "борщ")


@pytest.mark.parametrize("table", ["foods", "recipes"])
def test_update_refreshes_updated_at(conn, table):
    row_id = add_food(conn) if table == "foods" else add_recipe(conn)
    old = "2000-01-01T00:00:00Z"
    with conn:
        conn.execute(
            f"UPDATE {table} SET created_at = ?, updated_at = ? WHERE id = ?", (old, old, row_id)
        )
    assert conn.execute(f"SELECT updated_at FROM {table}").fetchone()[0] == old

    with conn:
        conn.execute(f"UPDATE {table} SET name = 'Нова назва' WHERE id = ?", (row_id,))

    created_at, updated_at = conn.execute(f"SELECT created_at, updated_at FROM {table}").fetchone()
    assert created_at == old
    assert updated_at != old
    assert updated_at.endswith("Z") and len(updated_at) == len(old)


def test_db_path_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv(db.DB_ENV, str(tmp_path / "custom.db"))
    assert db.db_path() == tmp_path / "custom.db"


def test_db_path_default_is_outside_the_repo(monkeypatch, tmp_path):
    monkeypatch.delenv(db.DB_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert db.db_path() == tmp_path / ".local/share/calories-mcp/calories.db"


def test_connect_creates_a_private_directory(monkeypatch, tmp_path):
    path = tmp_path / "data" / "nested" / "calories.db"
    monkeypatch.setenv(db.DB_ENV, str(path))

    db.connect().close()

    assert path.exists()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_migrate_after_another_connection_migrated_is_a_no_op(tmp_path, monkeypatch):
    # Two processes start on a new database: B reads user_version 0, then A migrates fully,
    # then B migrates. B must re-read the version under the write lock and do nothing.
    path = tmp_path / "calories.db"
    conn_a, conn_b = db.connect(path), db.connect(path)
    read_version = db.schema_version
    stale = []

    def schema_version_with_a_racing_migration(conn):
        version = read_version(conn)
        if conn is conn_b and not stale:
            stale.append(version)
            db.migrate(conn_a)
        return version

    monkeypatch.setattr(db, "schema_version", schema_version_with_a_racing_migration)

    assert db.migrate(conn_b) == LATEST

    assert stale == [0]
    assert read_version(conn_b) == LATEST
    assert table_names(conn_b) == TABLES
    assert not conn_b.in_transaction
    conn_a.close()
    conn_b.close()


def test_connect_waits_for_a_locked_database(tmp_path):
    conn = db.connect(tmp_path / "calories.db")

    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_TIMEOUT_S * 1000


def fake_migrations_dir(monkeypatch, tmp_path, names):
    package = tmp_path / "package"
    (package / "migrations" / "__pycache__").mkdir(parents=True)
    for name in names:
        (package / "migrations" / name).write_text("SELECT 1;\n")
    monkeypatch.setattr(db, "files", lambda _package: package)


def test_misnamed_migration_file_fails(monkeypatch, tmp_path):
    fake_migrations_dir(monkeypatch, tmp_path, ["0001_init.sql", "0002_add-index.sql"])

    with pytest.raises(RuntimeError, match="0002_add-index.sql"):
        db.migrations()


def test_non_sql_entries_in_migrations_are_ignored(monkeypatch, tmp_path):
    fake_migrations_dir(monkeypatch, tmp_path, ["0001_init.sql", "__init__.py", "README.md"])

    assert [v for v, _ in db.migrations()] == [1]


def test_connect_when_another_process_creates_the_directory_first(monkeypatch, tmp_path):
    # Another process creates the directory between our "does it exist?" and our mkdir.
    path = tmp_path / "data" / "calories.db"
    path.parent.mkdir(mode=0o755)
    path.parent.chmod(0o755)
    exists = Path.exists
    monkeypatch.setattr(
        Path, "exists", lambda self, **kw: False if self == path.parent else exists(self, **kw)
    )

    db.connect(path).close()

    assert path.exists()
    # Not ours: its mode is left as the other process set it.
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755


def test_connect_waits_to_switch_a_new_database_to_wal(tmp_path):
    path = tmp_path / "calories.db"
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    # Another process holds the write lock on the brand-new file: changing the journal mode
    # then fails at once, without waiting for the busy timeout.
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.2, holder.execute, ["COMMIT"])
    release.start()
    try:
        conn = db.connect(path)
    finally:
        release.join()
        holder.close()

    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()
