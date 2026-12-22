"""The SSH client, against the server of conftest.py."""

import json
import shutil
import socket
import threading
import time
from dataclasses import replace

import paramiko
import pytest

from vpsdoctor_mcp import ssh_client
from vpsdoctor_mcp.config import Server
from vpsdoctor_mcp.ssh_client import NoAnswerError, UnknownHostError, VpsError, VpsSSH

from .conftest import write_key


def test_it_runs_the_script_and_reads_its_json(sshd):
    sshd.handler = lambda channel, command: sshd.answer(
        channel, '{"services": {"nginx": "active"}}'
    )
    answer = VpsSSH(sshd.settings).run_script("service_logs.sh", "nginx", "50")
    assert answer == {"services": {"nginx": "active"}}
    assert sshd.commands == ["sudo -n /opt/vpsdoctor-mcp/service_logs.sh nginx 50"]


def test_arguments_are_quoted(sshd):
    VpsSSH(sshd.settings).run_script("snapshot.sh", "a b", "$(id)")
    assert sshd.commands == ["sudo -n /opt/vpsdoctor-mcp/snapshot.sh 'a b' '$(id)'"]


@pytest.mark.parametrize("name", ["../x.sh", "a/b.sh", "x", "x.sh; id", ""])
def test_only_names_of_scripts(sshd, name):
    with pytest.raises(ValueError):
        VpsSSH(sshd.settings).run_script(name)


def test_the_deadline_is_for_the_whole_script(sshd):
    """COMMAND_TIMEOUT did nothing in 0.2.1: a script that hung, hung the tool with it."""
    settings = replace(sshd.settings, command_timeout=1)

    def silent(channel, command):
        time.sleep(4)

    def slow(channel, command):
        for _ in range(20):
            channel.sendall(b" ")
            time.sleep(0.2)

    def never_ends(channel, command):
        channel.sendall(b"{}")
        channel.shutdown_write()
        time.sleep(4)

    for handler in (silent, slow, never_ends):
        sshd.handler = handler
        start = time.monotonic()
        with pytest.raises(NoAnswerError, match="did not answer in 1 seconds"):
            VpsSSH(settings).run_script("snapshot.sh")
        assert time.monotonic() - start < 2.5


def test_a_server_that_hangs_before_accepting_the_command(sshd):
    sshd.command_delay = 5
    start = time.monotonic()
    with pytest.raises(NoAnswerError, match="did not answer in 1 seconds"):
        VpsSSH(replace(sshd.settings, command_timeout=1)).run_script("snapshot.sh")
    assert time.monotonic() - start < 4


def test_a_script_can_have_more_time(sshd):
    def slow(channel, command):
        time.sleep(1.5)
        sshd.answer(channel, "{}")

    sshd.handler = slow
    settings = replace(sshd.settings, command_timeout=1)
    assert VpsSSH(settings).run_script("restart_service.sh", timeout=5) == {}


def test_a_lot_of_output(sshd, monkeypatch):
    lines = ["x" * 1000] * 1500
    sshd.handler = lambda channel, command: sshd.answer(channel, json.dumps({"lines": lines}))
    assert VpsSSH(sshd.settings).run_script("snapshot.sh") == {"lines": lines}
    monkeypatch.setattr(ssh_client, "MAX_OUTPUT", 100_000)
    with pytest.raises(VpsError, match="sent more than"):
        VpsSSH(sshd.settings).run_script("snapshot.sh")


def test_a_script_that_does_not_end(sshd):
    """The connection is cut, or somebody kills the script: it may have done its job or not."""

    def killed(channel, command):
        channel.sendall(b"{}")
        channel.close()

    for handler in (killed, lambda channel, command: channel.get_transport().close()):
        sshd.handler = handler
        with pytest.raises(NoAnswerError, match="cut before the script ended"):
            VpsSSH(sshd.settings).run_script("restart_service.sh", "nginx")


@pytest.mark.parametrize(
    "errors, code, expected",
    [
        ('{"ok":false,"error":"the reason"}', 1, "the reason"),
        ('noise\n{"error":"it died","log":["a","b"]}', 1, "it died\nLast lines of its log:\na\nb"),
        ('{"ok":false,"error":"x.sh is not installed on this server: run"}', 126, "are older than"),
        ("sudo: /opt/vpsdoctor-mcp/updates.sh: command not found", 1, "are older than"),
        ("sudo: a password is required", 1, "are older than"),
        (
            '{"ok":false,"error":"fail2ban is not installed on this server"}',
            1,
            "fail2ban is not installed on this server",
        ),
        ("sudo-rs: interactive authentication is required", 1, "are older than"),
        ("boom", 3, "exit status 3: boom"),
        ("", 1, "exit status 1: no message"),
    ],
)
def test_what_a_failed_script_says(sshd, errors, code, expected):
    sshd.handler = lambda channel, command: sshd.answer(channel, "", errors, code)
    with pytest.raises(VpsError) as error:
        VpsSSH(sshd.settings).run_script("updates.sh")
    assert expected in str(error.value)


@pytest.mark.parametrize("output", ["", "Welcome!", "[1]", "null"])
def test_an_answer_that_is_not_a_json_object(sshd, output):
    sshd.handler = lambda channel, command: sshd.answer(channel, output)
    with pytest.raises(VpsError, match="did not answer with JSON"):
        VpsSSH(sshd.settings).run_script("snapshot.sh")


def test_an_unknown_host_is_refused(sshd, tmp_path):
    for known_hosts in ("missing", "empty"):
        path = tmp_path / known_hosts
        if known_hosts == "empty":
            path.write_text("")
        with pytest.raises(UnknownHostError) as error:
            VpsSSH(replace(sshd.settings, known_hosts=str(path))).run_script("snapshot.sh")
        assert sshd.host_key.fingerprint in str(error.value)
    assert sshd.commands == []


def test_a_host_with_another_key_is_refused(sshd, tmp_path):
    key = write_key(tmp_path / "other")
    known_hosts = tmp_path / "changed"
    known_hosts.write_text(f"[127.0.0.1]:{sshd.port} {key}\n")
    with pytest.raises(VpsError, match="has changed"):
        VpsSSH(replace(sshd.settings, known_hosts=str(known_hosts))).run_script("snapshot.sh")
    assert sshd.commands == []


@pytest.fixture
def known_hosts(sshd, tmp_path):
    """Runs a script with a known_hosts that has these lines."""

    def run(*lines):
        file = tmp_path / "lines"
        file.write_bytes("\r\n".join(lines).encode("latin-1"))
        return VpsSSH(replace(sshd.settings, known_hosts=str(file))).run_script("snapshot.sh")

    return run


def test_lines_of_known_hosts_that_paramiko_does_not_understand(sshd, known_hosts, tmp_path):
    key, other = sshd.host_key.get_base64(), write_key(tmp_path / "other")
    assert known_hosts(
        "# a comment",
        "",
        f"@cert-authority *.example.com {other}",
        f"@revoked * {other}",
        "example.com ssh-ed25519 AAAAC3Nza",
        "example.com ssh-ed25519 not-base64!",
        "example.com ssh-new-kind AAAA",
        "caf\xe9 ssh-ed25519 AAAA",
        f"example.com,[127.0.0.1]:{sshd.port}   ssh-ed25519\t{key}  a comment",
    ) == {}  # fmt: skip


def test_a_revoked_key(sshd, known_hosts):
    key = f"ssh-ed25519 {sshd.host_key.get_base64()}"
    with pytest.raises(VpsError, match="is revoked"):
        known_hosts(f"@revoked * {key}", f"[127.0.0.1]:{sshd.port} {key}")
    assert sshd.commands == []


def test_a_known_hosts_that_can_not_be_read(sshd, tmp_path):
    with pytest.raises(VpsError, match="Can't read"):
        VpsSSH(replace(sshd.settings, known_hosts=str(tmp_path))).run_script("snapshot.sh")


def test_problems_with_the_key(sshd, tmp_path):
    write_key(tmp_path / "with_passphrase", b"secret")
    write_key(tmp_path / "not_authorized")
    (tmp_path / "not_a_key").write_text("ssh-ed25519 AAAA this is the public one")
    for name, expected in (
        ("missing", "There is no SSH key in"),
        ("with_passphrase", "has a passphrase"),
        ("not_authorized", "authentication failed"),
        ("not_a_key", "Can't connect"),
    ):
        with pytest.raises(VpsError) as error:
            VpsSSH(replace(sshd.settings, key_path=str(tmp_path / name))).run_script("snapshot.sh")
        assert expected in str(error.value), name


def test_only_the_key_of_the_settings(sshd, tmp_path, monkeypatch):
    """Not the ones of an agent or in ~/.ssh, which may open much more than this."""

    def agent():
        raise AssertionError("it has asked the agent")

    monkeypatch.setattr(paramiko.client, "Agent", agent)
    (tmp_path / ".ssh").mkdir()
    shutil.copy(sshd.settings.key_path, tmp_path / ".ssh" / "id_ed25519")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    write_key(tmp_path / "not_authorized")
    settings = replace(sshd.settings, key_path=str(tmp_path / "not_authorized"))
    with pytest.raises(VpsError, match="authentication failed"):
        VpsSSH(settings).run_script("snapshot.sh")


def test_problems_with_the_address(sshd):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        free_port = listener.getsockname()[1]
    with pytest.raises(VpsError, match=f"refuses connections on port {free_port}"):
        VpsSSH(replace(sshd.settings, port=free_port)).run_script("snapshot.sh")
    with pytest.raises(VpsError, match="does not exist, or there is no network"):
        VpsSSH(replace(sshd.settings, host="no-such-host.invalid")).run_script("snapshot.sh")


def test_a_name_with_an_address_that_does_not_answer(sshd, monkeypatch):
    """Like a server with an IPv6 address that this network can't reach."""

    class Socket(socket.socket):
        def connect(self, address):
            if address[0] == "192.0.2.1":
                raise TimeoutError
            super().connect(address)

    def addresses(*_, **__):
        kind = (socket.AF_INET, socket.SOCK_STREAM, 0, "")
        return [(*kind, (ip, sshd.port)) for ip in ("192.0.2.1", "127.0.0.1")]

    monkeypatch.setattr(socket, "socket", Socket)
    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    assert VpsSSH(sshd.settings).run_script("snapshot.sh") == {}


def test_a_server_that_does_not_get_to_the_login(sshd):
    def settings(listener):
        return Server(
            name="t", host="127.0.0.1", port=listener.getsockname()[1], user="u",
            key_path=__file__, connect_timeout=1,
        )  # fmt: skip

    start = time.monotonic()
    with socket.create_server(("127.0.0.1", 0)) as listener:  # it accepts and says nothing
        with pytest.raises(VpsError, match="did not answer on port"):
            VpsSSH(settings(listener)).run_script("snapshot.sh")

    sshd.login_delay = 3
    with pytest.raises(VpsError, match="did not answer on port"):
        VpsSSH(replace(sshd.settings, connect_timeout=1)).run_script("snapshot.sh")
    assert time.monotonic() - start < 6

    with socket.create_server(("127.0.0.1", 0)) as listener:  # what sshd does to who fails a lot
        threading.Thread(target=lambda: listener.accept()[0].close(), daemon=True).start()
        with pytest.raises(VpsError, match="closed the connection before the login"):
            VpsSSH(settings(listener)).run_script("snapshot.sh")


def test_a_few_connections_at_a_time(sshd):
    now, most, lock = 0, 0, threading.Lock()

    def count(channel, command):
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.2)
        with lock:
            now -= 1
        sshd.answer(channel, "{}")

    sshd.handler = count
    ssh = VpsSSH(sshd.settings)
    threads = [threading.Thread(target=ssh.run_script, args=("snapshot.sh",)) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(sshd.commands) == 12
    assert most <= ssh_client.MAX_CONNECTIONS
