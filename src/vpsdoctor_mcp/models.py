"""What each tool answers. The SDK publishes these models as the output schema of the tools.

The fields with a default are the ones the scripts of 0.2.1 did not send, so that vps_status and
vps_list_banned_ips keep working with a server that has not been updated yet.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from . import __version__


class Answer(BaseModel):
    server: str


# --- vps_status -------------------------------------------------------------------------------


class Memory(BaseModel):
    total_mb: int
    available_mb: int
    swap_total_mb: int
    swap_used_mb: int


class Disk(BaseModel):
    mount: str
    size_mb: int
    used_mb: int
    available_mb: int = Field(description="Without what the disk keeps for root")
    used_pct: int | None
    inodes_used_pct: int | None


class Process(BaseModel):
    pid: int
    name: str
    cpu_pct: int = Field(description="Of one core: 200 is two whole cores")
    memory_mb: int


class Certificate(BaseModel):
    name: str
    expiry: str | None
    days_left: int | None = None


class Backup(BaseModel):
    marker: str
    exists: bool = True
    age_hours: int | None
    max_age_hours: int = 48


class Status(Answer):
    problems: list[str] = Field(
        default=[], description="What needs attention. Empty when nothing was found"
    )
    services: dict[str, str]
    services_read_only: list[str] = []
    failed_units: list[str] = []
    disk_used_pct: int | None
    disks: list[Disk] = []
    ram_used_mb_of_total: str
    memory: Memory | None = None
    cpu_count: int | None = None
    cpu_used_pct: int | None = None
    load: list[float] = Field(default=[], description="Average of 1, 5 and 15 minutes")
    top_processes: list[Process] = []
    tls_certificates: list[Certificate] = []
    fail2ban: str | None = None
    fail2ban_banned_by_jail: dict[str, int] = {}
    last_backup: Backup | None = Field(
        default=None, description="Null when the server has no BACKUP_MARKER_PATH in config.sh"
    )
    uptime: str
    uptime_s: int | None = None
    time: str | None = None
    hostname: str | None = None
    os: str | None = None
    kernel: str | None = None
    scripts_version: str | None = None


def find_problems(status: Status) -> list[str]:
    """What a person would want to know first. The thresholds are the usual ones: 85 % of a disk,
    10 % of memory left, two processes waiting per core, two weeks for a certificate.
    """
    problems = [
        f"{name} is {state or 'unknown'}"
        for name, state in status.services.items()
        if state not in ("active", "running", "reloading", "activating")
    ]
    problems += [f"The unit {unit} has failed" for unit in status.failed_units]
    for disk in status.disks:
        if (disk.used_pct or 0) >= 85:
            left = f"{disk.available_mb / 1024:.1f} GB left"
            problems.append(f"The disk {disk.mount} is {disk.used_pct} % full ({left})")
        if (disk.inodes_used_pct or 0) >= 85:
            problems.append(
                f"The disk {disk.mount} has used {disk.inodes_used_pct} % of its inodes"
            )
    if not status.disks and (status.disk_used_pct or 0) >= 85:
        problems.append(f"The disk / is {status.disk_used_pct} % full")
    if status.memory and status.memory.available_mb < status.memory.total_mb / 10:
        problems.append(
            f"Only {status.memory.available_mb} MB of memory available of {status.memory.total_mb}"
        )
    if status.cpu_count and len(status.load) == 3 and status.load[1] >= 2 * status.cpu_count:
        problems.append(f"The load is {status.load[1]} with {status.cpu_count} cores")
    for certificate in status.tls_certificates:
        if certificate.days_left is None:
            if status.scripts_version:
                problems.append(f"Can't read the certificate {certificate.name}")
        elif certificate.days_left < 0:
            problems.append(f"The certificate {certificate.name} has expired")
        elif certificate.days_left < 15:
            when = {0: "less than a day", 1: "1 day"}.get(
                certificate.days_left, f"{certificate.days_left} days"
            )
            problems.append(f"The certificate {certificate.name} expires in {when}")
    if status.fail2ban == "stopped":
        problems.append("fail2ban is installed but it is not running")
    backup = status.last_backup
    if backup and not backup.exists:
        problems.append(f"There is no backup: {backup.marker} does not exist")
    elif backup and (backup.age_hours or 0) > backup.max_age_hours:
        problems.append(f"The last backup is {backup.age_hours} hours old")
    if advice := update_advice(status.scripts_version):
        problems.append(advice)
    return problems


def update_advice(scripts_version: str | None) -> str | None:
    """What to update when the scripts on the server are not from this version."""

    def numbers(version: str) -> list[int]:
        return [int(number) for number in re.findall(r"\d+", version)]

    if scripts_version == __version__:
        return None
    versions = (
        f"The scripts on the server are from version {scripts_version or '0.2.1 or older'} and "
        f"this program is {__version__}"
    )
    if scripts_version and numbers(scripts_version) > numbers(__version__):
        return f"{versions}: update the program on this computer"
    return f"{versions}: run install.sh of this version there"


# --- the other read-only tools ----------------------------------------------------------------


class LogSource(BaseModel):
    source: str = Field(description="journal, container output, or the path of a log file")
    lines: list[str]


class ServiceLogs(Answer):
    service: str
    state: str
    sources: list[LogSource]
    truncated: bool = Field(description="True if older lines were left out to keep this short")


class BannedIps(Answer):
    jail: str
    total: int = 0
    banned_ips: list[str]
    by_jail: dict[str, list[str]] = {}


class Login(BaseModel):
    user: str
    ip: str
    method: str
    times: int
    last: str


class FailedSource(BaseModel):
    ip: str
    attempts: int


class SshSettings(BaseModel):
    port: str
    permit_root_login: str
    password_authentication: str
    keyboard_interactive: str
    max_auth_tries: str
    allow_users: str = Field(description="Empty: any user")
    allow_groups: str


class SshActivity(Answer):
    hours: int
    logins: list[Login] = Field(description="Successful, without the ones of this tool")
    failed_attempts: int | None
    failed_from_ips: int | None
    top_failed: list[FailedSource]
    settings: SshSettings | None = Field(description="Null when sshd can't tell")


class Updates(Answer):
    manager: str
    pending: int
    security: int = Field(description="How many of the pending ones are security fixes")
    packages: list[str] = Field(description="The first 50")
    security_packages: list[str]
    lists_age_hours: int | None = Field(
        description="Hours since the last apt update, which is all apt knows. Null with dnf"
    )
    automatic: bool = Field(description="Whether the server installs its updates on its own")
    reboot_required: bool | None = Field(description="Null when there is no way to tell")


class Folder(BaseModel):
    path: str
    size_mb: int


class BigFile(BaseModel):
    path: str
    size_mb: int
    modified: str


class DiskUsage(Answer):
    folders: list[Folder] = Field(
        description="From 100 MB, up to four levels down. Each one includes the ones inside it"
    )
    files: list[BigFile] = Field(description="From 100 MB")
    complete: bool = Field(description="False if time ran out before looking at everything")


class Container(BaseModel):
    name: str
    image: str
    state: str
    health: str | None
    exit_code: int
    out_of_memory: bool = Field(description="The kernel killed it for using too much memory")
    restarts: int
    started_at: str
    ports: list[str]
    cpu: str | None = None
    memory: str | None = None


class Docker(Answer):
    installed: bool
    running: bool
    containers: list[Container]


class Timer(BaseModel):
    timer: str
    starts: str | None = Field(description="Null when what it starts is not there or is masked")
    last: str | None
    next: str | None
    result: str | None = Field(description="How the unit ended the last time it ran")


class Timers(Answer):
    timers: list[Timer]


class Port(BaseModel):
    protocol: str
    port: int
    address: str
    loopback_only: bool = Field(description="Only reachable from the server itself")
    process: str


class OpenPorts(Answer):
    ports: list[Port]
    firewall: str | None = Field(
        description="firewalld or ufw, if active. Null: none of them; there may be another one"
    )
    firewall_allows: list[str]


# --- actions ----------------------------------------------------------------------------------


class ActionResult(Answer):
    status: Literal["done", "needs_confirmation", "not_confirmed"]
    message: str
    state: str | None = Field(default=None, description="Of the service, after restarting it")
    confirmation_code: str | None = None
