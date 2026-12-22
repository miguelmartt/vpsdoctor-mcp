"""Disposable servers in Docker, with the real installer, sshd, sudo, systemd, nginx and fail2ban.

    E2E_DISTRO=debian13 pytest tests/e2e

Without E2E_DISTRO these tests are skipped. They need Docker and permission to run privileged
containers, which is what systemd takes. Each container is deleted when its tests end.
"""

import os
import subprocess
import time
import uuid
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import Client
from mcp.types import ElicitResult

from vpsdoctor_mcp.config import Server
from vpsdoctor_mcp.server import build_server
from vpsdoctor_mcp.ssh_client import VpsSSH

ROOT = Path(__file__).parents[2]
SOURCE = "/root/scripts"

# The base image and the package with sudo. Ubuntu 26.04 comes with sudo-rs, a new one in Rust.
DISTROS = {
    "debian13": ("debian:13-slim", "sudo"),
    "debian12": ("debian:12-slim", "sudo"),
    "ubuntu2604": ("ubuntu:26.04", "sudo-rs"),
    "ubuntu2404": ("ubuntu:24.04", "sudo"),
    "ubuntu2204": ("ubuntu:22.04", "sudo"),
    "alma10": ("almalinux:10", "sudo"),
    "alma9": ("almalinux:9", "sudo"),
}


def docker(*arguments: str, check: bool = True, **options) -> subprocess.CompletedProcess:
    result = subprocess.run(["docker", *arguments], capture_output=True, **options)
    if check and result.returncode:
        errors = (result.stdout + result.stderr).decode(errors="replace")
        raise AssertionError(f"docker {' '.join(arguments)[:300]}\n{errors[-3000:]}")
    return result


class Vps:
    """A server, and the key of the only person who uses it."""

    def __init__(self, image: str, folder: Path):
        self.name = f"vpsdoctor-test-{uuid.uuid4().hex[:8]}"
        options = "--privileged --cgroupns=private --tmpfs /run --tmpfs /run/lock -p 127.0.0.1::22"
        docker("run", "-d", "--rm", "--name", self.name, *options.split(), image)
        try:
            self._prepare(folder)
        except BaseException:
            self.delete()
            raise

    def delete(self) -> None:
        docker("rm", "-f", self.name, check=False)

    def _prepare(self, folder: Path) -> None:
        for _ in range(240):
            if self.run("systemctl is-system-running", check=False).strip() in (
                "running",
                "degraded",
            ):
                break
            time.sleep(0.25)
        key = Ed25519PrivateKey.generate()
        openssh = serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        self.public_key = key.public_key().public_bytes(*openssh).decode() + " tests"
        private = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
        (folder / "key").write_bytes(private)
        port = docker("port", self.name, "22").stdout.decode().split()[0].rsplit(":", 1)[1]
        host_key = self.run("cat /etc/ssh/ssh_host_ed25519_key.pub").split()[:2]
        (folder / "known_hosts").write_text(f"[127.0.0.1]:{port} {' '.join(host_key)}\n")
        self.server = Server(
            name="vps",
            host="127.0.0.1",
            port=int(port),
            user="vpsdoctor-mcp",
            key_path=str(folder / "key"),
            known_hosts=str(folder / "known_hosts"),
            allowed_services=("nginx", "mariadb"),
        )
        self.mcp = build_server({"vps": self.server})
        docker("cp", "-q", str(ROOT / "scripts"), f"{self.name}:{SOURCE}")

    def run(self, command: str, check: bool = True, stdin: bytes | None = None) -> str:
        """Runs a command as root, from inside the server."""
        result = docker(
            "exec", *(["-i"] if stdin else []), self.name, "bash", "-c", command,
            check=check, input=stdin,
        )  # fmt: skip
        return (result.stdout + result.stderr).decode(errors="replace")

    def install(self, *options: str, env: str = "", check: bool = True) -> str:
        quoted = " ".join(f"'{option}'" for option in options)
        return self.run(f"{env} bash {SOURCE}/install.sh {quoted}", check=check)

    def ssh(self, command: str, **changes) -> tuple[int, str, str]:
        """Runs a command over SSH with the key, as somebody who had stolen it would."""
        return VpsSSH(replace(self.server, **changes)).execute(command, 60)

    def call(self, tool: str, /, answer: bool | None = None, **arguments):
        """Calls a tool like an AI client. `answer` is what the person replies to the question; with
        None, it is a client that can't ask.
        """
        self.asked = []

        async def reply(context, params):
            self.asked.append(params.message)
            return ElicitResult(action="accept", content={"confirm": answer})

        async def talk():
            callback = {} if answer is None else {"elicitation_callback": reply}
            async with Client(self.mcp, **callback) as client:
                return await client.call_tool(tool, arguments)

        result = anyio.run(talk)
        self.error = result.content[0].text if result.is_error else ""
        return result.structured_content or {}


@pytest.fixture(scope="session")
def image() -> str:
    distro = os.getenv("E2E_DISTRO")
    if not distro:
        pytest.skip("needs Docker: set E2E_DISTRO to one of " + ", ".join(DISTROS))
    base, sudo = DISTROS[distro]
    tag = f"vpsdoctor-test:{distro}"
    docker(
        "build", "-q", "-t", tag, "--build-arg", f"BASE={base}", "--build-arg", f"SUDO={sudo}",
        str(Path(__file__).parent),
    )  # fmt: skip
    return tag


@pytest.fixture
def new_vps(image, tmp_path_factory):
    """Makes clean servers, and deletes them when the test ends."""
    servers = []

    def make() -> Vps:
        servers.append(Vps(image, tmp_path_factory.mktemp("vps")))
        return servers[-1]

    yield make
    for server in servers:
        server.delete()


@pytest.fixture(scope="session")
def vps(image, tmp_path_factory):
    """One server for the rest of the tests, with everything installed as the README says."""
    server = Vps(image, tmp_path_factory.mktemp("vps"))
    try:
        server.run("cat > /root/key.pub", stdin=server.public_key.encode())
        server.install("--public-key-file", "/root/key.pub")
        yield server
    finally:
        server.delete()
