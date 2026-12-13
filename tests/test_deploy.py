"""Checks of the deploy files (Docker, B2; systemd backup units, B3; the bot service, C2), as plain text: no YAML parser is installed, and none is
added for this (CLAUDE.md: ask before adding a dependency). The reasons behind each setting are
in the comments of deploy/docker/compose.yaml and in docs/deploy/hetzner.md."""

import functools
import json
import re
import textwrap
import tomllib
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import pytest

from calories_mcp import backup, bot, dates, db, remote, usda

ROOT = Path(__file__).parent.parent
COMPOSE = ROOT / "deploy" / "docker" / "compose.yaml"
COMPOSE_TEXT = COMPOSE.read_text()
SERVE = json.loads((ROOT / "deploy" / "docker" / "serve.json").read_text())
DOCKERFILE = (ROOT / "Dockerfile").read_text()
DOCKERIGNORE = (ROOT / ".dockerignore").read_text()
RUNBOOK = ROOT / "docs" / "deploy" / "hetzner.md"
SYSTEMD = ROOT / "deploy" / "systemd"
BACKUP_SERVICE = (SYSTEMD / "calories-mcp-backup.service").read_text()
BACKUP_TIMER = (SYSTEMD / "calories-mcp-backup.timer").read_text()
SERVER, SIDECAR, BOT = "calories-mcp", "tailscale", "bot"
SERVICES = [SIDECAR, SERVER, BOT]
# The services running the project image (the server and the bot): same user and hardening.
APP_SERVICES = [SERVER, BOT]


def service_names(text: str) -> list[str]:
    """The keys under top-level `services:`."""
    match = re.search(r"^services:\n((?:  .*\n|\s*\n)*)", text, re.MULTILINE)
    assert match, f"no services: in {COMPOSE}"
    return re.findall(r"^  ([A-Za-z0-9_.-]+):\s*$", match.group(1), re.MULTILINE)


def service_block(name: str) -> str:
    """The lines of one service under `services:`, up to the next service or top-level key."""
    pattern = rf"^  {re.escape(name)}:\n((?:    .*\n|\s*\n)*)"
    match = re.search(pattern, COMPOSE_TEXT, re.MULTILINE)
    assert match, f"no service {name!r} in {COMPOSE}"
    return match.group(1)


def key_block(service: str, key: str) -> str:
    """The indented lines under one key of a service (e.g. `environment:`)."""
    match = re.search(rf"^    {re.escape(key)}:\n((?:      .*\n|\s*\n)*)", service, re.MULTILINE)
    assert match, f"the service has no {key}:"
    return match.group(1)


def block_lines(block: str) -> list[str]:
    """A key block, dedented, without blank and comment lines."""
    lines = textwrap.dedent(block).splitlines()
    return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]


def scalar(service: str, key: str) -> str | None:
    match = re.search(rf"^    {re.escape(key)}: *\"?([^\"\n]*?)\"?\s*$", service, re.MULTILINE)
    return match.group(1) if match else None


@functools.cache
def env(service: str) -> dict[str, str]:
    """A service's `environment:` mapping, with the values unquoted."""
    lines = block_lines(key_block(service_block(service), "environment"))
    pairs = (line.split(":", 1) for line in lines)
    return {key.strip(): value.strip().strip('"') for key, value in pairs}


def without_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def test_the_services_are_the_sidecar_the_server_and_the_bot():
    assert service_names(COMPOSE_TEXT) == SERVICES


@pytest.mark.parametrize("name", APP_SERVICES)
def test_the_app_services_run_in_the_owners_time_zone(name):
    """TZ agrees with dates.KYIV (garmin-mcp without TZ showed the wrong day at 01:30 Kyiv)."""
    assert env(name)["TZ"] == str(dates.KYIV)


def test_the_server_listens_in_its_container_and_keeps_the_database_under_data():
    server = env(SERVER)
    database = PurePosixPath(server[db.DB_ENV])

    assert database.parent == PurePosixPath("/data")
    assert database.suffix == ".db"
    assert server[remote.HOST_ENV] == "0.0.0.0"
    # Quoted in compose.yaml for readability only: compose also accepts a bare number here.
    assert server[remote.PORT_ENV] == str(remote.DEFAULT_PORT)


def test_no_secret_values_in_compose():
    """Secrets come only from the env_files under /etc/calories-mcp; see compose.yaml."""
    text = without_comments(COMPOSE_TEXT)

    for name in (remote.TOKEN_ENV, usda.KEY_ENV, "TS_AUTHKEY", bot.TOKEN_ENV, bot.CHAT_ID_ENV):
        assert name not in text, name
    assert block_lines(key_block(service_block(SERVER), "env_file")) == ["- /etc/calories-mcp/env"]
    assert block_lines(key_block(service_block(SIDECAR), "env_file")) == [
        "- /etc/calories-mcp/tailscale.env"
    ]
    # Its own file: the bot token is not in the MCP server's environment (compose.yaml).
    assert block_lines(key_block(service_block(BOT), "env_file")) == [
        "- path: /etc/calories-mcp/telegram.env",
        "  required: false",
    ]


def test_only_the_bots_env_file_is_optional():
    """Compose loads every service's env_file before acting on one, and a missing required file
    fails every command of the project, the nightly backup's `run --rm --no-deps` included
    (PR #12 review). So telegram.env is `required: false` (Compose >= 2.24): without it only the
    bot exits 2 naming the variable. The server's and the sidecar's files stay required."""
    assert "required: false" in key_block(service_block(BOT), "env_file")
    for name in (SERVER, SIDECAR):
        assert "required" not in key_block(service_block(name), "env_file"), name
    assert "2.24" in service_block(BOT)  # the comment names the Compose version it needs


@pytest.mark.parametrize("name", SERVICES)
def test_service_logs_are_capped(name):
    """3 x 10 MB per container, the same block in both; why: compose.yaml (`logging`)."""
    assert block_lines(key_block(service_block(name), "logging")) == [
        "driver: json-file",
        "options:",
        '  max-size: "10m"',
        '  max-file: "3"',
    ]


def test_nothing_is_published():
    """Docker bypasses ufw for published ports: any `ports:` would open it to the internet."""
    text = without_comments(COMPOSE_TEXT)

    assert not re.search(r"^\s*(ports|expose):", text, re.MULTILINE)
    assert "network_mode" not in text
    assert "external:" not in text  # never join realbaza-web or garmin-mcp's network


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_has_a_memory_limit_and_restarts(name):
    """The VPS also runs the site and garmin-mcp: each container is capped at 256 MB."""
    service = service_block(name)

    assert scalar(service, "mem_limit") == "256m"
    assert scalar(service, "pids_limit")
    assert scalar(service, "restart") == "unless-stopped"
    assert block_lines(key_block(service, "security_opt")) == ["- no-new-privileges:true"]


def test_the_sidecar_hostname_differs_from_every_service_name():
    """Otherwise serve.json's proxy dials the sidecar itself (502); why: compose.yaml."""
    hostname = scalar(service_block(SIDECAR), "hostname")

    assert hostname, "the sidecar has no hostname:"
    assert hostname not in service_names(COMPOSE_TEXT)
    assert env(SIDECAR)["TS_HOSTNAME"] == "calories-mcp"
    assert re.search(r"--advertise-tags=tag:calories-mcp\b", env(SIDECAR)["TS_EXTRA_ARGS"])


@pytest.mark.parametrize("name", APP_SERVICES)
def test_the_app_services_are_unprivileged_and_read_only(name):
    service = service_block(name)

    assert scalar(service, "user") == "10002:10002"
    assert scalar(service, "read_only") == "true"
    assert block_lines(key_block(service, "tmpfs")) == ["- /tmp"]
    assert block_lines(key_block(service, "cap_drop")) == ["- ALL"]


@pytest.mark.parametrize("name", APP_SERVICES)
def test_data_is_a_bound_directory_that_docker_does_not_create(name):
    """The directory (SQLite's WAL files), never created by Docker as root; why: compose.yaml.
    The bot's bind is writable too, for WAL's -shm; its connection is read-only (bot.py)."""
    assert block_lines(key_block(service_block(name), "volumes")) == [
        "- type: bind",
        "  source: /var/lib/calories-mcp",
        "  target: /data",
        "  bind:",
        "    create_host_path: false",
    ]


def test_serve_json_funnels_to_the_server():
    """The proxy targets the server by compose service name and port, never the sidecar."""
    (site,) = SERVE["Web"].values()
    proxy = urlsplit(site["Handlers"]["/"]["Proxy"])

    assert proxy.scheme == "http"
    assert proxy.hostname in service_names(COMPOSE_TEXT)
    assert proxy.hostname not in (SIDECAR, scalar(service_block(SIDECAR), "hostname"))
    assert proxy.port == int(env(SERVER)[remote.PORT_ENV]) == remote.DEFAULT_PORT
    assert SERVE["AllowFunnel"] == dict.fromkeys(SERVE["Web"], True)
    assert SERVE["TCP"] == {"443": {"HTTPS": True}}


def test_dockerfile_runs_the_http_server_as_the_compose_user():
    """compose.yaml repeats the Dockerfile's APP_UID:APP_GID in `user:` on purpose."""
    uid = re.search(r"^ARG APP_UID=(\d+)\s*$", DOCKERFILE, re.MULTILINE)
    gid = re.search(r"^ARG APP_GID=(\d+)\s*$", DOCKERFILE, re.MULTILINE)

    assert uid and gid
    assert scalar(service_block(SERVER), "user") == f"{uid.group(1)}:{gid.group(1)}"
    assert re.search(r"^USER \$\{APP_UID\}:\$\{APP_GID\}\s*$", DOCKERFILE, re.MULTILINE)
    assert re.search(r"groupadd --system --gid \$\{APP_GID\} ", DOCKERFILE)
    assert re.search(r"useradd --system --uid \$\{APP_UID\} --gid \$\{APP_GID\} ", DOCKERFILE)
    assert re.search(r"install -d -o \$\{APP_UID\} -g \$\{APP_GID\} -m 700 /data\b", DOCKERFILE)
    assert re.search(r'^ENTRYPOINT \["calories-mcp", "--http"\]\s*$', DOCKERFILE, re.MULTILINE)
    health = rf"^HEALTHCHECK[\s\S]*?{re.escape(remote.HEALTH_PATH)}"
    assert re.search(health, DOCKERFILE, re.MULTILINE)


DOCKERIGNORE_RULES = [
    line.strip() for line in DOCKERIGNORE.splitlines() if line.strip() and not line.startswith("#")
]


def in_build_context(path: str) -> bool:
    """.dockerignore semantics: the last matching rule wins, and a rule that matches a directory
    matches everything under it."""
    parts = path.split("/")
    included = True
    for rule in DOCKERIGNORE_RULES:
        pattern = rule.removeprefix("!")
        if any(fnmatch("/".join(parts[:i]), pattern) for i in range(1, len(parts) + 1)):
            included = rule.startswith("!")
    return included


def test_the_build_context_is_an_allowlist_of_what_the_image_needs():
    """Everything is excluded, then only the Dockerfile's inputs come back; secrets, the diary
    and caches stay out, inside src/ too."""
    assert DOCKERIGNORE_RULES[0] == "*"
    assert [rule for rule in DOCKERIGNORE_RULES if rule.startswith("!")] == [
        "!pyproject.toml",
        "!uv.lock",
        "!README.md",
        "!LICENSE",
        "!src",
    ]
    for path in (
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "LICENSE",
        "src/calories_mcp/db.py",
        "src/calories_mcp/migrations/0001_init.sql",
    ):
        assert in_build_context(path), path
    for path in (
        ".env",
        ".env.local",
        "calories.db",
        "calories.db-wal",
        "backups/calories.db",
        "tests/test_deploy.py",
        ".git/config",
        ".venv/bin/python",
        "src/calories_mcp/__pycache__/db.cpython-312.pyc",
        "src/calories.db",
        "src/calories_mcp/calories.db-shm",
        "src/.env",
    ):
        assert not in_build_context(path), path


def test_the_runbook_never_puts_the_token_in_command_arguments():
    """Rule 4 of the runbook: a header in curl's argv is visible in `ps` while curl runs, so the
    bearer token goes to curl on stdin (`-H @-`), never as `-H "Authorization: Bearer $T"`."""
    in_argv = re.compile(r"""(?:-H|--header)\s+["']?Authorization:\s*Bearer\s+\$""", re.IGNORECASE)
    offending = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(RUNBOOK.read_text().splitlines(), 1)
        if in_argv.search(line)
    ]
    assert not offending, f"{RUNBOOK} passes the token in argv:\n" + "\n".join(offending)


def unit_settings(text: str) -> dict[str, dict[str, list[str]]]:
    """A systemd unit as {section: {key: [values]}}, without `#` and `;` comments."""
    sections: dict[str, dict[str, list[str]]] = {}
    current = None
    for line in without_comments(text).splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], {})
            continue
        key, _, value = line.partition("=")
        assert current is not None, f"setting outside a section: {line}"
        current.setdefault(key.strip(), []).append(value.strip())
    return sections


def test_the_backup_service_runs_a_one_off_container_of_the_server_service():
    """Why each part of the command: the header comment of calories-mcp-backup.service."""
    unit = unit_settings(BACKUP_SERVICE)
    service = unit["Service"]
    compose = "/opt/calories-mcp/deploy/docker/compose.yaml"

    assert service["Type"] == ["oneshot"]
    assert service["WorkingDirectory"] == ["/opt/calories-mcp"]
    assert service.get("User", ["root"]) == ["root"]
    run = f"run --rm --no-deps --entrypoint {backup.PROG} {SERVER}"
    assert service["ExecStart"] == [f"/usr/bin/docker compose -f {compose} {run}"]
    assert SERVER in service_names(COMPOSE_TEXT)
    assert (ROOT / compose.removeprefix("/opt/calories-mcp/")) == COMPOSE
    assert unit["Unit"]["Requires"] == ["docker.service"]
    assert unit["Unit"]["After"] == ["docker.service"]


def test_the_backup_entrypoint_is_a_packaged_script():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    assert pyproject["project"]["scripts"][backup.PROG] == "calories_mcp.backup:main"


def test_the_backup_timer_runs_daily_in_kyiv_and_catches_up():
    timer = unit_settings(BACKUP_TIMER)

    (calendar,) = timer["Timer"]["OnCalendar"]
    assert re.fullmatch(r"\*-\*-\* 0[0-9]:[0-5][0-9]:00 " + re.escape(str(dates.KYIV)), calendar)
    assert timer["Timer"]["Persistent"] == ["true"]
    assert timer["Timer"]["RandomizedDelaySec"]
    assert timer["Install"]["WantedBy"] == ["timers.target"]
    assert "Unit" not in timer["Timer"]  # the same-named .service is the default


@pytest.mark.parametrize("text", [BACKUP_SERVICE, BACKUP_TIMER], ids=["service", "timer"])
def test_the_backup_units_hold_no_secrets(text):
    """No secret names or values, no env files: the one-off container gets compose's env_file."""
    body = without_comments(text)

    for name in (remote.TOKEN_ENV, usda.KEY_ENV, "TS_AUTHKEY", "tskey-"):
        assert name not in text, name
    assert not re.search(
        r"^\s*(Environment|EnvironmentFile|LoadCredential|SetCredential)=", body, re.MULTILINE
    )
    assert "/etc/calories-mcp" not in body


def runbook_section(heading: str) -> list[str]:
    """The lines of the runbook section whose heading starts with `heading` (e.g. "### 10.1."),
    up to the next heading of the same or a higher level."""
    level = heading.split(" ", 1)[0]
    lines = RUNBOOK.read_text().splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(heading)]
    assert len(starts) == 1, f"{RUNBOOK}: expected one section {heading!r}, found {len(starts)}"
    end = next(
        (
            i
            for i in range(starts[0] + 1, len(lines))
            if re.match(rf"#{{1,{len(level)}}} ", lines[i])
        ),
        len(lines),
    )
    return lines[starts[0] + 1 : end]


def first_line(lines: list[str], pattern: str) -> int:
    found = [i for i, line in enumerate(lines) if re.search(pattern, line)]
    assert found, f"no line matching {pattern!r}"
    return found[0]


def test_the_timer_is_enabled_only_after_the_image_is_rebuilt():
    """A server deployed before B3 runs an image without calories-mcp-backup: after `git pull`
    the image must be rebuilt (`up -d --build`) before the timer runs it, or every run fails."""
    section = runbook_section("### 10.1.")

    pull = first_line(section, r"\bgit pull\b")
    build = first_line(section, r"^… up -d --build\b")
    enable = first_line(section, r"systemctl enable --now calories-mcp-backup\.timer")
    assert pull < build < enable


def test_each_restore_snapshots_into_its_own_directory():
    """make_backup replaces the day's file, so a fixed `--dir` loses the first pre-restore copy
    when a second restore runs the same day: the directory carries the time of the run."""
    section = runbook_section("### 10.3.")

    (command,) = [line for line in section if f"--entrypoint {backup.PROG}" in line]
    match = re.search(r"--dir\s+(\"[^\"]*\"|\S+)\s*$", command)
    assert match, command
    directory = match.group(1).strip('"')
    assert directory.startswith("/data/before-restore-")
    assert "$(date +%Y%m%d-%H%M%S)" in directory


def test_the_bot_runs_the_packaged_bot_script_on_the_servers_database():
    service = service_block(BOT)
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    assert pyproject["project"]["scripts"][bot.PROG] == "calories_mcp.bot:main"
    assert re.search(rf'^    entrypoint: \["{re.escape(bot.PROG)}"\]\s*$', service, re.MULTILINE)
    assert scalar(service, "image") == scalar(service_block(SERVER), "image")
    assert env(BOT)[db.DB_ENV] == env(SERVER)[db.DB_ENV]
    assert set(env(BOT)) == {db.DB_ENV, "TZ"}


def test_the_bot_has_no_inherited_http_healthcheck():
    """The image's HEALTHCHECK polls the server's /health; the bot serves nothing."""
    assert block_lines(key_block(service_block(BOT), "healthcheck")) == ["disable: true"]


def test_the_bot_is_on_its_own_network():
    """Outbound only: not on the server's network, so it cannot reach :8000 or the sidecar."""
    assert block_lines(key_block(service_block(BOT), "networks")) == ["- calories-mcp-bot"]
    networks = re.search(r"^networks:\n((?:  .*\n|\s*\n)*)", COMPOSE_TEXT, re.MULTILINE)
    assert networks
    assert re.findall(r"^  ([A-Za-z0-9_.-]+):", networks.group(1), re.MULTILINE) == [
        "calories-mcp",
        "calories-mcp-bot",
    ]


def test_the_runbook_never_puts_the_bot_token_in_command_arguments():
    """The bot token is part of the Bot API URL: the runbook gives curl that URL on stdin
    (`printf … | curl -K -`, printf is a shell builtin), never as an argument (rule 4)."""
    lines = RUNBOOK.read_text().splitlines()
    with_url = [line.strip() for line in lines if "api.telegram.org/bot" in line]

    assert with_url
    for line in with_url:
        assert line.startswith("printf "), line
        assert re.search(r"\|\s*curl\b.*\s-K\s+-(\s|$)", line), line
