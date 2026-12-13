"""Shared fixtures: every test runs on its own temporary database, never the owner's."""

import pytest

from calories_mcp import db


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    """Point `CALORIES_MCP_DB` at a fresh file, so `build_server()` and tools never touch
    the default `~/.local/share/calories-mcp/calories.db`."""
    path = tmp_path / "calories.db"
    monkeypatch.setenv(db.DB_ENV, str(path))
    return path


@pytest.fixture
def conn(tmp_db):
    """A migrated connection to the test database."""
    connection = db.connect(tmp_db)
    db.migrate(connection)
    yield connection
    connection.close()
