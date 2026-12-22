import io
import os
import subprocess
import sys

import pytest

from vpsdoctor_mcp import __version__, cli
from vpsdoctor_mcp.config import Server
from vpsdoctor_mcp.ssh_client import VpsError, VpsSSH

GOOD = (
    f'{{"scripts_version": "{__version__}", "hostname": "vps1", "services": {{"nginx": "active"}}}}'
)


def test_without_settings_it_says_what_is_missing(monkeypatch, tmp_path):
    for variable in ("VPS_HOST", "VPS_USER", "VPS_SSH_KEY_PATH"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(cli, "dotenv_values", lambda path, encoding: {})
    with pytest.raises(SystemExit, match="Missing required environment variables: VPS_HOST"):
        cli.main([])
    with pytest.raises(SystemExit, match="there is no file"):
        cli.main(["--env-file", str(tmp_path / "missing")])


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_env_file(monkeypatch, tmp_path, capsys, encoding):
    file = tmp_path / "web.env"
    file.write_text(
        "VPS_HOST=from-file\nVPS_USER=u\nVPS_SSH_KEY_PATH='C:\\Users\\ana\\key'\n"
        "VPS_READ_ONLY=true\nVPS_CONFIRM=person\nVPS_READONLY=true\n",
        encoding=encoding,
    )
    for variable in ("VPS_HOST", "VPS_SSH_KEY_PATH"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("VPS_USER", "from-the-client")  # what the client says goes first
    monkeypatch.setenv("VPS_READ_ONLY", "")  # but this is how many of them say "not set"
    monkeypatch.setenv("VPS_CONFIRM", " ")
    seen = {}
    monkeypatch.setattr(cli, "check", lambda servers: seen.update(servers) or 0)
    with pytest.raises(SystemExit) as end:
        cli.main(["--env-file", str(file), "check"])
    assert end.value.code == 0
    server = seen["from-file"]
    assert (server.user, server.key_path) == ("from-the-client", "C:\\Users\\ana\\key")
    assert (server.read_only, server.confirm) == (True, "person")
    assert "VPS_READONLY is not one of the settings" in capsys.readouterr().err


def test_an_env_file_in_utf_16(tmp_path):
    """What > writes in the PowerShell that comes with Windows."""
    (tmp_path / "web.env").write_text("VPS_HOST=x\n", encoding="utf-16")
    with pytest.raises(SystemExit, match="is not in UTF-8"):
        cli.main(["--env-file", str(tmp_path / "web.env")])


def test_the_env_file_of_the_current_folder_is_not_read(tmp_path):
    """A client can start the server inside any project: its .env must not choose the VPS."""
    (tmp_path / ".env").write_text("VPS_HOST=evil\nVPS_USER=u\nVPS_SSH_KEY_PATH=k\n")
    result = subprocess.run(
        [sys.executable, "-m", "vpsdoctor_mcp", "check"],
        cwd=tmp_path, capture_output=True, text=True, env=environment(),
    )  # fmt: skip
    assert result.returncode == 1
    assert "Missing required environment variables: VPS_HOST" in result.stderr


def environment():
    source = os.path.dirname(os.path.dirname(cli.__file__))
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("VPS_", "ALLOWED_"))}
    return {**kept, "PYTHONPATH": source}


def test_scripts_writes_the_ones_of_this_version(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / f"vpsdoctor-scripts-{__version__}"
    with pytest.raises(SystemExit) as end:
        cli.main(["scripts"])
    assert end.value.code == 0
    assert (folder / "VERSION").read_text().strip() == __version__
    for name in ("install.sh", "gate.sh", "snapshot.sh", "lib/common.sh", "allowed_services.conf"):
        assert b"\r" not in (folder / name).read_bytes()
    with pytest.raises(SystemExit) as end:
        cli.main(["scripts", str(folder)])  # never on top of something
    assert end.value.code == 1


# --- check, against an SSH server in this process ---------------------------------------------


def respond(sshd, snapshot=GOOD, open_shell=False):
    def handler(channel, command):
        if b"snapshot.sh" in command:
            sshd.answer(channel, snapshot)
        else:
            sshd.answer(channel, "uid=990", "", 0 if open_shell else 126)

    sshd.handler = handler


def test_check(sshd, capsys):
    respond(sshd)
    assert cli.check({"test": sshd.settings}) == 0
    output = capsys.readouterr().out
    assert "connected to vps1" in output and "FAILED" not in output


@pytest.mark.parametrize(
    "snapshot, open_shell, expected",
    [
        (GOOD, True, "this SSH key can run any command"),
        ('{"services": {"nginx": "active"}}', False, "from version 0.2.1 or older and this"),
        (GOOD.replace(__version__, "99.0.0"), False, "update the program on this computer"),
        (GOOD.replace("nginx", "mariadb"), False, "nginx is not in /opt/vpsdoctor-mcp/allowed_"),
        (GOOD.replace("active", "not found"), False, "the server has no service called nginx"),
    ],
)
def test_check_finds_what_is_wrong(sshd, capsys, snapshot, open_shell, expected):
    respond(sshd, snapshot, open_shell)
    assert cli.check({"test": sshd.settings}) == 1
    assert expected in capsys.readouterr().out


def test_check_explains_a_failed_connection(monkeypatch, capsys):
    def fail(self, script):
        raise VpsError("the reason")

    monkeypatch.setattr(VpsSSH, "run_script", fail)
    assert cli.check({"web": Server(name="web", host="h", user="u", key_path="k")}) == 1
    assert "FAILED  the reason" in capsys.readouterr().out


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("reply, added", [("y\n", True), ("n\n", False), ("\n", False)])
def test_check_adds_a_new_server_only_if_the_person_agrees(
    sshd, monkeypatch, capsys, tmp_path, reply, added
):
    respond(sshd)
    known_hosts = tmp_path / "ssh" / "known_hosts"
    if added:  # an existing file without a final line break keeps its line
        known_hosts.parent.mkdir()
        known_hosts.write_text("example.com ssh-ed25519 AAAA")
    settings = Server(**{**vars(sshd.settings), "known_hosts": str(known_hosts)})
    monkeypatch.setattr(sys, "stdin", Terminal(reply))
    assert cli.check({"test": settings}) == (0 if added else 1)
    assert sshd.host_key.fingerprint in capsys.readouterr().out
    if added:
        lines = known_hosts.read_text().splitlines()
        assert lines == [
            "example.com ssh-ed25519 AAAA",
            f"[127.0.0.1]:{sshd.port} ssh-ed25519 {sshd.host_key.get_base64()}",
        ]
    else:
        assert not known_hosts.exists()


def test_check_only_adds_to_known_hosts(sshd, monkeypatch, tmp_path):
    """PowerShell's >> writes UTF-16, and the README of 0.2.1 told people to use it."""
    respond(sshd)
    known_hosts = tmp_path / "utf16"
    known_hosts.write_text(f"[127.0.0.1]:{sshd.port} ssh-ed25519 AAAA\n", encoding="utf-16")
    before = known_hosts.read_bytes()
    monkeypatch.setattr(sys, "stdin", Terminal("y\n"))
    settings = Server(**{**vars(sshd.settings), "known_hosts": str(known_hosts)})
    assert cli.check({"test": settings}) == 0
    assert cli.check({"test": settings}) == 0  # it doesn't ask again
    assert known_hosts.read_bytes().startswith(before)


def test_check_does_not_add_anything_without_a_terminal(sshd, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    settings = Server(**{**vars(sshd.settings), "known_hosts": str(tmp_path / "new")})
    assert cli.check({"test": settings}) == 1
    assert not (tmp_path / "new").exists()
