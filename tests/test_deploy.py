"""Checks of the Docker deploy files (B2), as plain text: no YAML parser is installed, and none is
added for this (CLAUDE.md: ask before adding a dependency)."""

import json
import re
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
COMPOSE = ROOT / "deploy" / "docker" / "compose.yaml"
SERVE = ROOT / "deploy" / "docker" / "serve.json"
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
SERVICES = ["tailscale", "calories-mcp"]


def compose() -> str:
    return COMPOSE.read_text()


def service_names(text: str) -> list[str]:
    """The keys under top-level `services:`."""
    match = re.search(r"^services:\n((?:  .*\n|\s*\n)*)", text, re.MULTILINE)
    assert match, f"no services: in {COMPOSE}"
    return re.findall(r"^  ([A-Za-z0-9_.-]+):\s*$", match.group(1), re.MULTILINE)


def service_block(text: str, name: str) -> str:
    """The lines of one service under `services:`, up to the next service or top-level key."""
    match = re.search(rf"^  {re.escape(name)}:\n((?:    .*\n|\s*\n)*)", text, re.MULTILINE)
    assert match, f"no service {name!r} in {COMPOSE}"
    return match.group(1)


def key_block(service: str, key: str) -> str:
    """The indented lines under one key of a service (e.g. `environment:`)."""
    match = re.search(rf"^    {re.escape(key)}:\n((?:      .*\n|\s*\n)*)", service, re.MULTILINE)
    assert match, f"the service has no {key}:"
    return match.group(1)


def scalar(service: str, key: str) -> str | None:
    match = re.search(rf"^    {re.escape(key)}: *\"?([^\"\n]*?)\"?\s*$", service, re.MULTILINE)
    return match.group(1) if match else None


def without_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def test_the_services_are_the_sidecar_and_the_server():
    assert service_names(compose()) == SERVICES


def test_calories_mcp_runs_in_the_owners_time_zone():
    """The code computes "today" in Europe/Kyiv itself (dates.KYIV); TZ keeps the container's
    own clock in agreement. garmin-mcp without TZ showed the night before last at 01:30 Kyiv."""
    env = key_block(service_block(compose(), "calories-mcp"), "environment")

    assert re.search(r"^      TZ: \"?Europe/Kyiv\"?\s*$", env, re.MULTILINE), env


def test_the_database_is_under_data():
    env = key_block(service_block(compose(), "calories-mcp"), "environment")

    assert re.search(r"^      CALORIES_MCP_DB: \"?/data/[^/\s\"]+\.db\"?\s*$", env, re.MULTILINE), (
        env
    )
    assert re.search(r"^      CALORIES_MCP_HOST: \"?0\.0\.0\.0\"?\s*$", env, re.MULTILINE), env
    assert re.search(r"^      CALORIES_MCP_PORT: \"8000\"\s*$", env, re.MULTILINE), env


def test_no_secret_values_in_compose():
    """Secrets come only from the env_file under /etc/calories-mcp, written by the owner."""
    text = without_comments(compose())

    for name in ("CALORIES_MCP_TOKEN", "USDA_FDC_API_KEY", "TS_AUTHKEY"):
        assert name not in text, name
    server = service_block(compose(), "calories-mcp")
    assert key_block(server, "env_file").strip() == "- /etc/calories-mcp/env"
    sidecar = service_block(compose(), "tailscale")
    assert key_block(sidecar, "env_file").strip() == "- /etc/calories-mcp/tailscale.env"


@pytest.mark.parametrize("name", SERVICES)
def test_service_logs_are_capped(name):
    """Docker's default json-file driver has no size limit, and internet scanners hit the
    Funnel URL every day (each request is a 401 line in calories-mcp's log), so on a VPS that
    also runs the production site the logs would grow without bound. 3 files x 10 MB caps
    each container at ~30 MB. The block is the same in every service."""
    logging = key_block(service_block(compose(), name), "logging")

    assert textwrap.dedent(logging).strip().splitlines() == [
        "driver: json-file",
        "options:",
        '  max-size: "10m"',
        '  max-file: "3"',
    ], logging


def test_nothing_is_published():
    """Docker bypasses ufw for published ports: any `ports:` would open it to the internet.
    The only way in is Tailscale Funnel."""
    text = without_comments(compose())

    assert not re.search(r"^\s*(ports|expose):", text, re.MULTILINE)
    assert "network_mode" not in text
    assert "external:" not in text  # never join realbaza-web or garmin-mcp's network


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_has_a_memory_limit_and_restarts(name):
    """The VPS also runs the site and garmin-mcp: each container is capped at 256 MB."""
    service = service_block(compose(), name)

    assert scalar(service, "mem_limit") == "256m"
    assert scalar(service, "pids_limit")
    assert scalar(service, "restart") == "unless-stopped"
    assert key_block(service, "security_opt").strip() == "- no-new-privileges:true"


def test_the_sidecar_hostname_differs_from_every_service_name():
    """Docker maps a container's own hostname to its own IP in /etc/hosts: with
    `hostname: calories-mcp`, serve.json's http://calories-mcp:8000 would dial the sidecar
    itself and Funnel would answer 502 (garmin-mcp hit this on 12.12.2026)."""
    text = compose()
    sidecar = service_block(text, "tailscale")
    hostname = scalar(sidecar, "hostname")

    assert hostname, "the sidecar has no hostname:"
    assert hostname not in service_names(text)
    env = key_block(sidecar, "environment")
    assert re.search(r"^      TS_HOSTNAME: \"?calories-mcp\"?\s*$", env, re.MULTILINE), env
    assert re.search(r"--advertise-tags=tag:calories-mcp\b", env), env


def test_calories_mcp_is_unprivileged_and_read_only():
    service = service_block(compose(), "calories-mcp")

    assert scalar(service, "user") == "10002:10002"
    assert scalar(service, "read_only") == "true"
    assert key_block(service, "tmpfs").strip() == "- /tmp"
    assert key_block(service, "cap_drop").strip() == "- ALL"


def test_data_is_a_bound_directory_that_docker_does_not_create():
    """The bind is the directory, not the db file: SQLite in WAL mode creates calories.db-wal
    and calories.db-shm next to the database. `create_host_path: false`: a dir Docker created
    would belong to root, and the server (10002) could not write to it."""
    volumes = key_block(service_block(compose(), "calories-mcp"), "volumes")

    assert re.search(r"^      - type: bind\s*$", volumes, re.MULTILINE), volumes
    assert re.search(r"^        source: /var/lib/calories-mcp\s*$", volumes, re.MULTILINE), volumes
    assert re.search(r"^        target: /data\s*$", volumes, re.MULTILINE), volumes
    assert re.search(r"^          create_host_path: false\s*$", volumes, re.MULTILINE), volumes


def test_serve_json_funnels_to_the_server():
    serve = json.loads(SERVE.read_text())
    domain = "${TS_CERT_DOMAIN}:443"

    assert serve["TCP"] == {"443": {"HTTPS": True}}
    assert serve["Web"][domain]["Handlers"] == {"/": {"Proxy": "http://calories-mcp:8000"}}
    assert serve["AllowFunnel"] == {domain: True}


def test_dockerfile_runs_the_http_server_as_10002():
    text = DOCKERFILE.read_text()

    assert re.search(r"^USER 10002:10002\s*$", text, re.MULTILINE)
    assert re.search(r'^ENTRYPOINT \["calories-mcp", "--http"\]\s*$', text, re.MULTILINE)
    assert re.search(r"install -d -o 10002 -g 10002 -m 700 /data\b", text)
    assert re.search(r"^HEALTHCHECK .*", text, re.MULTILINE)
    assert "/health" in text


@pytest.mark.parametrize("pattern", [".env", ".env.*", "*.db", "*.db-wal", "*.db-shm", "backups"])
def test_dockerignore_keeps_secrets_and_the_diary_out_of_the_build(pattern):
    lines = [line.strip() for line in DOCKERIGNORE.read_text().splitlines()]

    assert pattern in lines
    assert not any(line.startswith("!") for line in lines)  # no re-includes
