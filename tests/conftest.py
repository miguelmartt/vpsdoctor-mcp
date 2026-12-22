"""A real SSH server in this same process, that answers or misbehaves as each test asks."""

import socket
import threading
import time
from contextlib import suppress

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from paramiko.common import cMSG_CHANNEL_SUCCESS

from vpsdoctor_mcp.config import Server


def write_key(path, passphrase=None):
    encryption = (
        serialization.BestAvailableEncryption(passphrase)
        if passphrase
        else serialization.NoEncryption()
    )
    key = Ed25519PrivateKey.generate()
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, encryption
        )
    )
    return key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    ).decode()  # fmt: skip


class Transport(paramiko.Transport):
    """Knows when it has told the client that its command is accepted. A real server never sends
    anything of the answer before that, and with threads it could happen here.
    """

    def __init__(self, connection):
        super().__init__(connection)
        self.accepted = threading.Event()

    def _send_user_message(self, data):
        super()._send_user_message(data)
        if data.asbytes().startswith(cMSG_CHANNEL_SUCCESS):
            self.accepted.set()


class Sshd(paramiko.ServerInterface):
    """Accepts one key. `handler(channel, command)` decides what each command answers, and it can
    take some seconds to let the user in or to accept a command.
    """

    login_delay = command_delay = 0.0

    def __init__(self, folder):
        write_key(folder / "host_key")
        self.host_key = paramiko.Ed25519Key(filename=str(folder / "host_key"))
        self.public_key = write_key(folder / "key").split()[1]
        self.commands = []
        self.handler = lambda channel, command: self.answer(channel, "{}")
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        known_hosts = folder / "known_hosts"
        known_hosts.write_text(
            f"[127.0.0.1]:{self.port} ssh-ed25519 {self.host_key.get_base64()}\n"
        )
        self.settings = Server(
            name="test", host="127.0.0.1", port=self.port, user="doctor",
            key_path=str(folder / "key"), known_hosts=str(known_hosts), command_timeout=5,
        )  # fmt: skip
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(connection,), daemon=True).start()

    def serve(self, connection):
        transport = Transport(connection)
        transport.add_server_key(self.host_key)
        with suppress(paramiko.SSHException, OSError, EOFError):  # a client that leaves
            transport.start_server(server=self)

    @staticmethod
    def answer(channel, output="", errors="", code=0):
        channel.sendall(output.encode())
        channel.sendall_stderr(errors.encode())
        channel.send_exit_status(code)
        channel.close()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        time.sleep(self.login_delay)
        good = username == "doctor" and key.get_base64() == self.public_key
        return paramiko.AUTH_SUCCESSFUL if good else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else 1

    def check_channel_exec_request(self, channel, command):
        time.sleep(self.command_delay)

        def run():
            channel.get_transport().accepted.wait(5)
            with suppress(paramiko.SSHException, OSError, EOFError):
                self.handler(channel, command)

        self.commands.append(command.decode())
        threading.Thread(target=run, daemon=True).start()
        return True


@pytest.fixture
def sshd(tmp_path):
    server = Sshd(tmp_path)
    yield server
    server.listener.close()
