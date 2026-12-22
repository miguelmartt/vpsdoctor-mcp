"""Runs the scripts of the scripts/ folder on the server, over SSH.

Nothing else can be run from here: a call is always "sudo -n <folder>/<script>.sh <arguments>". On
the server the key is tied to gate.sh, which only lets those scripts through, and the sudo rule
lists them one by one.
"""

import json
import re
import shlex
import socket
import threading
import time
from typing import Any

import paramiko
from paramiko.hostkeys import HostKeyEntry

from . import __version__
from .config import Server

MAX_OUTPUT = 2_000_000  # bytes: more than any script prints
MAX_CONNECTIONS = 4  # at once to one server; sshd starts to turn new ones down at ten

UPDATE_HINT = (
    f"The scripts on the server are older than this version ({__version__}). Copy the scripts "
    "folder of this version to the server and run install.sh again; see Updating in the README."
)
BLOCKED_HINT = (
    "After a few failed attempts, fail2ban or sshd itself may stop answering this computer for a "
    "while."
)


class VpsError(RuntimeError):
    """What went wrong with the server, in words a person can act on."""


class NoAnswerError(VpsError):
    """The script was started and didn't answer in time: it may have done its job or not."""


class UnknownHostError(VpsError):
    """The server's key is not in known_hosts."""

    def __init__(self, server: Server, key: paramiko.PKey):
        super().__init__(
            f"The key of {server.host} is not in {server.known_hosts}, so there is no way to know "
            f"it is really your server. It says it is {key.fingerprint}. Run `vpsdoctor-mcp check` "
            "on the computer where this runs to compare it and add it."
        )
        self.key = key


class _RefuseUnknownHosts(paramiko.MissingHostKeyPolicy):
    def __init__(self, server: Server, revoked: set[str]):
        self.server, self.revoked = server, revoked

    def missing_host_key(
        self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey
    ) -> None:
        if key.get_base64() in self.revoked:
            raise VpsError(
                f"{self.server.known_hosts} says that the key of {self.server.host} "
                f"({key.fingerprint}) is revoked, so there is no connection"
            )
        raise UnknownHostError(self.server, key)


class VpsSSH:
    """Opens a connection for each call. They come one by one, when somebody asks something."""

    def __init__(self, server: Server):
        self.server = server
        self._free = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def run_script(self, script: str, *arguments: str, timeout: float = 0) -> dict[str, Any]:
        """Runs one script and returns the JSON object it prints. It waits COMMAND_TIMEOUT
        seconds, or `timeout` if it is longer.
        """
        if not re.fullmatch(r"[a-z0-9_]+\.sh", script):
            raise ValueError(f"invalid script name: {script!r}")
        path = f"{self.server.scripts_dir}/{script}"
        code, output, errors = self.execute(
            shlex.join(["sudo", "-n", path, *arguments]),
            max(timeout, self.server.command_timeout),
        )
        if code != 0:
            raise VpsError(self._explain(script, code, errors or output))
        try:
            answer = json.loads(output)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise VpsError(
                f"{script} on {self.server.label} did not answer with JSON: {output[:300]!r}"
            )
        return answer

    def execute(self, command: str, timeout: float) -> tuple[int, str, str]:
        """Exit status, output and errors of a command."""
        with self._free:
            client = self._connect()
            # paramiko waits for ever for the server to accept a command. If it hangs right there,
            # closing the connection is what ends the wait.
            deadline = time.monotonic() + timeout
            alarm = threading.Timer(timeout + 1, client.close)
            alarm.start()
            try:
                return self._read(client, command, deadline)
            except (paramiko.SSHException, OSError, EOFError) as exc:
                if isinstance(exc, TimeoutError) or time.monotonic() > deadline:
                    message = f"{self.server.label} did not answer in {timeout:.0f} seconds"
                else:
                    message = (
                        f"The connection to {self.server.label} was cut before the script ended: "
                        f"{exc}"
                    )
                raise NoAnswerError(message) from exc
            finally:
                alarm.cancel()
                client.close()

    def _connect(self) -> paramiko.SSHClient:
        server = self.server
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(
            _RefuseUnknownHosts(server, self._load_known_hosts(client.get_host_keys()))
        )
        try:
            client.connect(
                hostname=server.host,
                port=server.port,
                username=server.user,
                key_filename=server.key_path,
                timeout=server.connect_timeout,
                banner_timeout=server.connect_timeout,
                auth_timeout=server.connect_timeout,
                allow_agent=False,
                look_for_keys=False,
                # paramiko gives up on a name with several addresses when the first one is silent.
                sock=socket.create_connection((server.host, server.port), server.connect_timeout),
            )
        except Exception as exc:
            client.close()
            if isinstance(exc, VpsError):
                raise
            raise VpsError(self._explain_connection(exc)) from exc
        return client

    def _load_known_hosts(self, keys: paramiko.HostKeys) -> set[str]:
        """Puts in `keys` the ones of known_hosts, and returns the revoked ones. Line by line,
        because one that paramiko doesn't understand, like that of a certificate authority, would
        leave out the whole file.
        """
        revoked: set[str] = set()
        try:
            with open(self.server.known_hosts, encoding="utf-8", errors="replace") as file:
                lines = [line.split() for line in file]
        except FileNotFoundError:
            return revoked  # nothing is known yet
        except OSError as exc:
            raise VpsError(f"Can't read {self.server.known_hosts}: {exc.strerror}") from exc
        for fields in lines:
            if len(fields) > 3 and fields[0] == "@revoked":
                revoked.add(fields[3])
        for number, fields in enumerate(lines, 1):
            if len(fields) < 3 or fields[0][0] in "#@" or fields[2] in revoked:
                continue
            try:
                entry = HostKeyEntry.from_line(" ".join(fields), number)
            except Exception:
                continue
            for name in entry.hostnames if entry else []:
                keys.add(name, entry.key.get_name(), entry.key)
        return revoked

    def _read(
        self, client: paramiko.SSHClient, command: str, deadline: float
    ) -> tuple[int, str, str]:
        # One deadline for everything. The timeout of a channel is only for each read, so a script
        # that prints a little every now and then would never reach it.
        def left() -> float:
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError
            return seconds

        transport = client.get_transport()
        assert transport is not None
        channel = transport.open_session(timeout=left())
        channel.settimeout(left())
        channel.exec_command(command)

        def read(receive: Any) -> str:
            data = b""
            while True:
                channel.settimeout(left())
                chunk = receive(65536)
                if not chunk:
                    return data.decode("utf-8", errors="replace")
                data += chunk
                if len(data) > MAX_OUTPUT:
                    raise VpsError(f"{self.server.label} sent more than {MAX_OUTPUT} bytes")

        output, errors = read(channel.recv), read(channel.recv_stderr)
        while not channel.exit_status_ready():
            left()
            time.sleep(0.02)
        code = channel.recv_exit_status()
        if code == -1:
            raise EOFError("there is no exit status, so it may have been killed")
        return code, output, errors

    def _explain_connection(self, exc: Exception) -> str:
        server = self.server
        if isinstance(exc, paramiko.BadHostKeyException):
            return (
                f"The key of {server.host} has changed: it is {exc.key.fingerprint} and "
                f"{server.known_hosts} has {exc.expected_key.fingerprint}. If you have not "
                "reinstalled the server, somebody may be in the middle of the connection. If you "
                "have, delete the old line and run `vpsdoctor-mcp check`."
            )
        if isinstance(exc, FileNotFoundError):
            return f"There is no SSH key in {server.key_path} (VPS_SSH_KEY_PATH)"
        if isinstance(exc, PermissionError):
            return f"Can't read the SSH key {server.key_path} (VPS_SSH_KEY_PATH): {exc.strerror}"
        if isinstance(exc, paramiko.PasswordRequiredException):
            return (
                f"The SSH key {server.key_path} has a passphrase and there is nobody here to type "
                "it. Create a key only for this, without one: it can't do anything but run the "
                "scripts."
            )
        no_answer = (
            f"{server.host} did not answer on port {server.port} in {server.connect_timeout} "
            "seconds. Is it on? Does a firewall block this computer?"
        )
        # paramiko tells in these ways that time ran out before the login or in the middle of it.
        if (
            isinstance(exc, TimeoutError)
            or isinstance(exc.__context__, TimeoutError)
            or str(exc) in ("No existing session", "Authentication timeout.")
        ):
            return no_answer
        if isinstance(exc, paramiko.AuthenticationException):
            return (
                f"{server.host} does not accept the SSH key {server.key_path} for the user "
                f"{server.user}: authentication failed. Check that install.sh was run with the "
                ".pub file of that key, and that AllowUsers in the configuration of sshd, if it "
                f"is there, includes {server.user}."
            )
        if isinstance(exc, socket.gaierror):
            return f"The address {server.host} (VPS_HOST) does not exist, or there is no network"
        if isinstance(exc, ConnectionRefusedError):
            return (
                f"{server.host} refuses connections on port {server.port}. Is that the port of its "
                f"SSH (VPS_PORT)? {BLOCKED_HINT}"
            )
        if "SSH protocol banner" in str(exc) or isinstance(exc, (EOFError, ConnectionError)):
            return f"{server.host} closed the connection before the login. {BLOCKED_HINT}"
        return f"Can't connect to {server.host} on port {server.port}: {exc}"

    def _explain(self, script: str, code: int, errors: str) -> str:
        """The error of a script. The ones of this version print it as JSON."""
        lines = errors.strip().splitlines()
        try:
            answer = json.loads(lines[-1])
            message = str(answer["error"]).strip()
        except (IndexError, KeyError, TypeError, ValueError):
            answer, message = {}, ""
        if ".sh is not installed on this server" in message:  # and not fail2ban
            return UPDATE_HINT
        if message:
            log = [str(line) for line in answer.get("log") or []]
            return "\n".join([message, *(["Last lines of its log:"] if log else []), *log])
        # Without JSON, the one who complains is sudo: the rule doesn't have that script, or the
        # script isn't there. A server with the scripts of 0.2.1 says this about the new ones.
        text = errors.strip()[-500:]
        if re.search(r"(password|authentication) is required|command not found|not allowed", text):
            return f"{UPDATE_HINT} (sudo says: {text})"
        where = f"{script} failed on {self.server.label} with exit status {code}"
        return f"{where}: {text or 'no message'}"
