"""The command line. Without arguments it is the MCP server, which is how a client starts it."""

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

import paramiko
from dotenv import load_dotenv

from . import __version__
from .config import ConfigError, Server, load_servers
from .server import build_server
from .ssh_client import UnknownHostError, VpsError, VpsSSH


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vpsdoctor-mcp",
        description="MCP server to look after a Linux VPS over SSH. Without a command it serves "
        "MCP on its standard input and output, which is how an AI client starts it.",
    )
    parser.add_argument("--version", action="version", version=f"vpsdoctor-mcp {__version__}")
    parser.add_argument("--env-file", metavar="FILE", help="read the settings from this file")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("check", help="test the settings, the connection and the server's setup")
    scripts = commands.add_parser("scripts", help="write the scripts for the server in a folder")
    scripts.add_argument("folder", nargs="?", default="vpsdoctor-scripts", help="%(default)s")
    arguments = parser.parse_args(argv)

    if arguments.command == "scripts":
        sys.exit(write_scripts(Path(arguments.folder)))

    # Without --env-file, the .env of a clone of the repository. Never the one of the current
    # folder: a client can start this in any project, which would then choose the server.
    file = Path(arguments.env_file or Path(__file__).parents[2] / ".env")
    if arguments.env_file and not file.is_file():
        sys.exit(f"vpsdoctor-mcp: there is no file {file}")
    try:
        load_dotenv(file, encoding="utf-8-sig")  # Windows likes to put a mark at the beginning
    except UnicodeDecodeError:
        sys.exit(f"vpsdoctor-mcp: {file} is not in UTF-8. Save it again with that encoding")
    try:
        servers = load_servers()
    except ConfigError as exc:
        sys.exit(f"vpsdoctor-mcp: {exc}")

    # To stderr, which is where a client keeps the log of its servers: every change made.
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("paramiko").setLevel(logging.CRITICAL)  # ssh_client.py explains what fails
    if arguments.command == "check":
        sys.exit(check(servers))
    if sys.stdin.isatty():
        print(
            "This is an MCP server: your AI client starts it and talks to it. To try your settings "
            "by hand, run: vpsdoctor-mcp check",
            file=sys.stderr,
        )
    build_server(servers).run(transport="stdio")


def write_scripts(folder: Path) -> int:
    source = Path(__file__).parent / "scripts"  # where the installed package has them
    if not source.is_dir():
        source = Path(__file__).parents[2] / "scripts"  # and in a clone of the repository
    if folder.exists():
        print(f"{folder} already exists: delete it or choose another folder", file=sys.stderr)
        return 1
    shutil.copytree(source, folder)
    print(f"The scripts of version {__version__} are in {folder}. Copy that folder to the server")
    print("and run install.sh there, as the README explains.")
    return 0


# --- check ------------------------------------------------------------------------------------


def check(servers: dict[str, Server]) -> int:
    good = True
    for server in servers.values():
        print(f"{server.label}, user {server.user}, port {server.port}")
        try:
            good = check_server(server) and good
        except VpsError as exc:
            print(f"  FAILED  {exc}")
            good = False
        print()
    return 0 if good else 1


def check_server(server: Server) -> bool:
    """Goes through everything that has to be right, in the order in which it would fail."""
    ssh = VpsSSH(server)
    try:
        status = ssh.run_script("snapshot.sh")
    except UnknownHostError as exc:
        return trust(server, exc.key) and check_server(server)
    ok(f"connected to {status.get('hostname') or server.host}")

    good = True
    version = status.get("scripts_version")
    if version == __version__:
        ok(f"its scripts are from this version, {version}")
    else:
        good = False
        print(
            f"  FAILED  its scripts are from version {version or '0.2.1 or older'} and this is "
            f"{__version__}. Run install.sh of this version on the server"
        )

    # gate.sh has to be there: without it this key opens a shell.
    if ssh.execute("id", server.command_timeout)[0] == 0:
        good = False
        print("  FAILED  this SSH key can run any command there. Run install.sh to tie it down")
    else:
        ok("the SSH key can't run anything but the scripts")

    there = status.get("services", {})
    listed = f"{server.scripts_dir}/allowed_services.conf on the server"
    read_only = status.get("services_read_only", [])
    for service in server.services:
        if service not in there:
            good = False
            print(
                f"  FAILED  {service} is not in {listed}, so the scripts will refuse it: add it "
                "there, or take it out of your settings"
            )
        elif service in read_only and server.can_restart(service):
            print(f"  NOTE    {service} is read-only on the server: no restarts")
        elif there[service] == "not found":
            good = False
            print(
                f"  FAILED  the server has no service called {service}: take it out of your "
                f"settings and of {listed}"
            )
    if server.services and good:
        ok(f"services: {', '.join(server.services)}")
    if server.read_only:
        print("  NOTE    VPS_READ_ONLY is on: nothing can be changed on this server")
    return good


def ok(text: str) -> None:
    print(f"  OK      {text}")


def trust(server: Server, key: paramiko.PKey) -> bool:
    """Shows the key of a server seen for the first time and adds it to known_hosts if the person
    recognises it.
    """
    print(f"  This computer does not know {server.host} yet. Its key is:")
    print(f"      {key.fingerprint} ({key.get_name()})")
    print("  install.sh prints it at the end. On the server you can see it with:")
    print("      for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf $f; done")
    if not sys.stdin.isatty():
        print("  FAILED  run this in a terminal to add it")
        return False
    if input("  Is it the same? Add it to known_hosts? [y/N] ").strip().lower() not in ("y", "yes"):
        print("  FAILED  the key is not known, so there is no connection")
        return False
    name = server.host if server.port == 22 else f"[{server.host}]:{server.port}"
    path = Path(server.known_hosts)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(f"{text}{name} {key.get_name()} {key.get_base64()}\n")
    os.chmod(path, 0o600)
    return True
