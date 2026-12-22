"""The settings, read from environment variables. Nothing sensitive is written in the code."""

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# A systemd service (nginx, wg-quick@wg0) or a Docker container (docker:web). The scripts on the
# server check names with the same expression (scripts/lib/common.sh).
SERVICE_NAME = re.compile(r"(docker:)?[A-Za-z0-9][A-Za-z0-9_.@-]*")
SERVER_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
SCRIPTS_DIR = re.compile(r"(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+")

# Every setting. All but the first can end in the name of a server.
SETTINGS = (
    "VPS_SERVERS",
    "VPS_HOST",
    "VPS_USER",
    "VPS_SSH_KEY_PATH",
    "VPS_PORT",
    "VPS_KNOWN_HOSTS",
    "VPS_READ_ONLY",
    "VPS_CONFIRM",
    "ALLOWED_SERVICES",
    "READ_ONLY_SERVICES",
    "SCRIPTS_DIR",
    "SSH_CONNECT_TIMEOUT",
    "COMMAND_TIMEOUT",
)


class ConfigError(RuntimeError):
    """A setting is missing or wrong. The message says which one and what it should be."""


@dataclass(frozen=True)
class Server:
    """One VPS and what can be done with it."""

    name: str
    host: str
    user: str
    key_path: str
    port: int = 22
    known_hosts: str = os.path.expanduser("~/.ssh/known_hosts")
    scripts_dir: str = "/opt/vpsdoctor-mcp"
    allowed_services: tuple[str, ...] = ("nginx",)
    read_only_services: tuple[str, ...] = ()
    read_only: bool = False
    confirm: str = "auto"
    connect_timeout: int = 10
    command_timeout: int = 20

    @property
    def label(self) -> str:
        return self.host if self.name == self.host else f"{self.name} ({self.host})"

    @property
    def services(self) -> tuple[str, ...]:
        """Every service that can be looked at. Only some of them can be restarted."""
        return tuple(dict.fromkeys(self.allowed_services + self.read_only_services))

    def can_restart(self, service: str) -> bool:
        return (
            not self.read_only
            and service in self.allowed_services
            and service not in self.read_only_services
        )


class _Variables:
    """The variables of one server. With VPS_SERVERS=web,db, the ones of web end in _WEB, and a
    variable without that ending is the value for all of them.
    """

    def __init__(self, env: Mapping[str, str], suffix: str, problems: list[str]):
        self.env, self.suffix, self.problems = env, suffix, problems

    def get(self, variable: str) -> tuple[str, str]:
        """The name of the variable that applies and its value. An empty one is as if it wasn't
        there: VPS_READ_ONLY_DB="" must not undo the VPS_READ_ONLY=true of all the servers.
        """
        own = variable + self.suffix
        key = own if self.env.get(own, "").strip() else variable
        return key, self.env.get(key, "").strip()

    def text(self, variable: str, default: str = "") -> str:
        key, value = self.get(variable)
        if re.search(r"[\x00-\x1f]", value):  # "C:\Users\ana" has a \a: a bell, for a .env file
            self.problems.append(
                f"{key} has a control character: in a file, write it without double quotes, "
                f"because \\ means something else inside them: {value!r}"
            )
        return value or default

    def number(self, variable: str, default: int, maximum: int) -> int:
        key, value = self.get(variable)
        if not value:
            return default
        if value.isdecimal() and 1 <= int(value) <= maximum:
            return int(value)
        self.problems.append(f"{key} must be a number from 1 to {maximum}, not {value!r}")
        return default

    def flag(self, variable: str) -> bool:
        key, value = self.get(variable)
        if not value or value.lower() in ("false", "no", "off", "0"):
            return False
        if value.lower() not in ("true", "yes", "on", "1"):
            self.problems.append(f"{key} must be true or false, not {value!r}")
        return True

    def services(self, variable: str, default: tuple[str, ...]) -> tuple[str, ...]:
        own = variable + self.suffix
        key = own if own in self.env else variable
        if key not in self.env:
            return default
        names = split(self.env[key])  # empty is an answer here: no service at all
        for name in names:
            if not SERVICE_NAME.fullmatch(name):
                self.problems.append(f"{key} has something that is not a service name: {name!r}")
        return names


def split(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def load_servers(env: Mapping[str, str]) -> dict[str, Server]:
    """The servers in these variables, by name. Raises ConfigError with everything that is wrong,
    not only with the first problem.
    """
    problems: list[str] = []
    names = split(env.get("VPS_SERVERS", ""))
    for name in names:
        if not SERVER_NAME.fullmatch(name):
            problems.append(
                f"VPS_SERVERS: {name!r} is not a valid name (lowercase letters, numbers and -)"
            )
    if len(set(names)) != len(names):
        problems.append("VPS_SERVERS has the same name twice")

    servers = {}
    for name in names or ("",):
        server = _load_server(_Variables(env, _suffix(name), problems), name)
        servers[server.name] = server
    if problems:
        raise ConfigError("\n".join(dict.fromkeys(problems)))
    return servers


def not_settings(env: Mapping[str, str], servers: Iterable[str]) -> list[str]:
    """The variables that look like a setting and are none, like VPS_READONLY. Whoever wrote that
    one believes that the server is protected.
    """
    suffixes = ["", *(_suffix(name) for name in servers)]
    known = {setting + suffix for setting in SETTINGS for suffix in suffixes}
    starts = ("VPS_", *(f"{setting}_" for setting in SETTINGS))
    return sorted(name for name in env if name.startswith(starts) and name not in known)


def _suffix(name: str) -> str:
    return "_" + name.upper().replace("-", "_") if name else ""


def _load_server(variables: _Variables, name: str) -> Server:
    problems = variables.problems
    host = variables.text("VPS_HOST").strip("[]")
    # Without this, a server whose address was forgotten would silently be one of the others.
    if name and not variables.env.get("VPS_HOST" + variables.suffix, "").strip():
        host = ""
    user, key_path = variables.text("VPS_USER"), variables.text("VPS_SSH_KEY_PATH")
    missing = [
        variable
        for variable, value in (
            ("VPS_HOST" + variables.suffix, host),
            ("VPS_USER", user),
            ("VPS_SSH_KEY_PATH", key_path),
        )
        if not value
    ]
    if missing:
        problems.append("Missing required environment variables: " + ", ".join(missing))
    if re.search(r"[@/\s\]]", host) or host.count(":") == 1:
        problems.append(
            f"VPS_HOST must be only the address, without user or port (VPS_PORT): {host!r}"
        )

    scripts_dir = variables.text("SCRIPTS_DIR", Server.scripts_dir).rstrip("/")
    if not SCRIPTS_DIR.fullmatch(scripts_dir):
        problems.append(f"SCRIPTS_DIR must be an absolute path on the server, not {scripts_dir!r}")
    confirm = variables.text("VPS_CONFIRM", Server.confirm).lower()
    if confirm not in ("auto", "person"):
        problems.append(f"VPS_CONFIRM must be auto or person, not {confirm!r}")

    return Server(
        name=name or host,
        host=host,
        user=user,
        key_path=os.path.expanduser(key_path),
        port=variables.number("VPS_PORT", Server.port, 65535),
        known_hosts=os.path.expanduser(variables.text("VPS_KNOWN_HOSTS", Server.known_hosts)),
        scripts_dir=scripts_dir,
        allowed_services=variables.services("ALLOWED_SERVICES", Server.allowed_services),
        read_only_services=variables.services("READ_ONLY_SERVICES", ()),
        read_only=variables.flag("VPS_READ_ONLY"),
        confirm=confirm,
        connect_timeout=variables.number("SSH_CONNECT_TIMEOUT", Server.connect_timeout, 300),
        command_timeout=variables.number("COMMAND_TIMEOUT", Server.command_timeout, 600),
    )
