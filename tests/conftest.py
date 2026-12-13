"""Shared fixtures: every test runs on its own temporary database, never the owner's, and
without network access."""

import socket

import httpx2
import pytest
from helpers import install_off, install_usda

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


class NetworkBlocked(RuntimeError):
    """A test tried to reach the network."""


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Refuse every outgoing IP connection and DNS lookup. Unix sockets stay allowed: asyncio
    and the in-process `mcp.Client` use them, not the network."""

    def refuse(*args, **kwargs):
        raise NetworkBlocked("network access in a test")

    real_connect = socket.socket.connect

    def connect(sock, address):
        if sock.family == socket.AF_UNIX:
            return real_connect(sock, address)
        refuse()

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def unexpected_off_request(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"unexpected Open Food Facts request: {request.url}")


@pytest.fixture(autouse=True)
def failing_off_client(monkeypatch):
    """The process-wide Open Food Facts client, on a transport that fails the test if it is
    called; OFF tests install their own stub with `install_off` (tests/helpers.py)."""
    install_off(monkeypatch, unexpected_off_request)


def unexpected_usda_request(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"unexpected USDA request: {request.url.path}")


@pytest.fixture(autouse=True)
def failing_usda_client(monkeypatch):
    """The process-wide USDA client: not configured (no key, whatever the owner's environment
    holds) and on a transport that fails the test if it is called anyway; USDA tests install
    their own stub with a fake key (`install_usda`, tests/helpers.py)."""
    monkeypatch.delenv("USDA_FDC_API_KEY", raising=False)
    install_usda(monkeypatch, unexpected_usda_request, api_key=None)
