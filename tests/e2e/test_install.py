"""install.sh: what it leaves on the server, updating, and what it refuses to do."""

import re
import subprocess

import paramiko
import pytest

from vpsdoctor_mcp.ssh_client import VpsSSH

from .conftest import ROOT, SOURCE

STATUS = "sudo -n /opt/vpsdoctor-mcp/snapshot.sh"


def test_the_key_only_runs_the_scripts(vps):
    code, output, _ = vps.ssh(STATUS)
    assert code == 0 and '"services"' in output

    for command in (
        "id",
        "",
        "sudo -n id",
        "sudo -n /bin/bash",
        "sudo -n /opt/vpsdoctor-mcp/install.sh",
        "sudo -n /opt/vpsdoctor-mcp/gate.sh",
        "sudo -n /opt/vpsdoctor-mcp/lib/common.sh",
        f"{STATUS}; id",
        f"{STATUS} $(id)",
        f"{STATUS}\nid",
        "cat > ~/.ssh/authorized_keys",
    ):
        code, output, errors = vps.ssh(command)
        assert code != 0, command
        assert "uid=" not in output + errors, command


def test_the_key_opens_no_files_tunnels_or_terminals(vps):
    client = VpsSSH(vps.server)._connect()
    transport = client.get_transport()
    with pytest.raises((paramiko.SSHException, EOFError)):
        client.open_sftp()
    with pytest.raises(paramiko.ChannelException, match="prohibited"):
        transport.open_channel("direct-tcpip", ("127.0.0.1", 80), ("127.0.0.1", 0))
    with pytest.raises(paramiko.SSHException):
        transport.request_port_forward("", 0)
    with pytest.raises(paramiko.SSHException):
        transport.open_session().get_pty()
    client.close()


def test_the_user_can_only_run_the_scripts_as_root(vps):
    """Even with a shell of its own, which gate.sh does not give."""
    as_user = "runuser -u vpsdoctor-mcp --"
    assert '"services"' in vps.run(f"{as_user} {STATUS}")
    assert "uid=0" not in vps.run(f"{as_user} sudo -n id", check=False)
    assert "uid=0" not in vps.run(f"{as_user} sudo -n /opt/vpsdoctor-mcp/gate.sh", check=False)
    # Nor can it change the scripts, or let another key in.
    for path in ("/opt/vpsdoctor-mcp/snapshot.sh", "/home/vpsdoctor-mcp/.ssh/authorized_keys"):
        vps.run(f"! {as_user} bash -c 'echo x >> {path}' 2>/dev/null")
    vps.run(f"! {as_user} mv /home/vpsdoctor-mcp/.ssh /home/vpsdoctor-mcp/old 2>/dev/null")


def test_installing_again_keeps_the_settings_and_the_key(new_vps):
    vps = new_vps()
    vps.install("--public-key", vps.public_key)
    folder = "/opt/vpsdoctor-mcp"
    vps.run(f"echo 'nginx read-only' > {folder}/allowed_services.conf")
    vps.run(f"echo 'BACKUP_MARKER_PATH=/tmp/ok' > {folder}/config.sh")
    keys = "/home/vpsdoctor-mcp/.ssh/authorized_keys"
    before = vps.run(f"cat {folder}/allowed_services.conf {folder}/config.sh {keys}")

    output = vps.install()
    vps.install("--public-key", vps.public_key)  # the same key again is not a second key

    assert "Keeping the SSH key" in output
    assert vps.run(f"cat {folder}/allowed_services.conf {folder}/config.sh {keys}") == before
    assert vps.ssh(STATUS)[0] == 0


def test_without_a_key_it_creates_one_only_the_first_time(new_vps):
    vps = new_vps()
    key = "/home/vpsdoctor-mcp/.ssh/id_ed25519"
    assert key in vps.install()
    with open(vps.server.key_path, "w", newline="\n") as file:
        file.write(vps.run(f"cat {key}"))
    vps.run(f"rm {key}")  # as the instructions say, once it is on the computer

    vps.install()

    assert vps.ssh(STATUS)[0] == 0


def test_it_refuses_what_would_open_a_hole(new_vps):
    vps = new_vps()
    vps.run("mkdir -p /home/somebody && useradd -d /home/somebody somebody")
    vps.run("chown somebody /home/somebody")
    private_key = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"  # apart, or CI takes it for a leak
    for options, env, reason in (
        (("--public-key", private_key), "", "private key"),
        (("--public-key", 'command="id" ssh-ed25519 AAAA'), "", "not a public SSH key"),
        (("--public-key", "ssh-ed25519 AAAA broken"), "", "not a public SSH key"),
        (("--nonsense",), "", "unknown option"),
        ((), "SCRIPTS_DIR=/home/somebody/scripts", "must belong to root"),
        ((), "SCRIPTS_DIR='/opt/x y'", "SCRIPTS_DIR must be"),
        ((), "SVC_USER=root", "is root"),
        ((), "SVC_USER='x ALL'", "not a valid user name"),
    ):
        output = vps.install(*options, env=env, check=False)
        assert reason in output, (options, env)
        assert "Installed" not in output
    vps.run("! test -e /opt/vpsdoctor-mcp && ! test -e /etc/sudoers.d/vpsdoctor-mcp")


def test_it_warns_when_sshd_will_not_let_the_user_in(vps):
    vps.run("cp /etc/ssh/sshd_config /root/ && mkdir -p /run/sshd")
    try:
        assert "WARNING" not in vps.install()
        for line, blocked in (
            ("AllowUsers root", True),
            ("AllowUsers root vpsdoctor-*", False),
            ("AllowGroups root", True),
            ("DenyUsers vpsdoctor-mcp", True),
        ):
            vps.run(f"cp /root/sshd_config /etc/ssh/ && sed -i '1i {line}' /etc/ssh/sshd_config")
            output = vps.install()
            assert ("WARNING: sshd will not let" in output) == blocked, line
            assert (line in output) == blocked
    finally:
        vps.run("cp /root/sshd_config /etc/ssh/sshd_config")


def test_updating_a_server_with_0_2_1(new_vps):
    vps = new_vps()
    old = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "archive", "v0.2.1", "scripts"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout  # fmt: skip
    vps.run("mkdir /root/old && tar -x -C /root/old", stdin=old)
    # 0.2.1 only worked where the .ssh folder was already there.
    vps.run("useradd --system --create-home --shell /bin/bash vpsdoctor-mcp")
    vps.run("install -d -o vpsdoctor-mcp -g vpsdoctor-mcp -m 700 /home/vpsdoctor-mcp/.ssh")
    vps.run("bash /root/old/scripts/install.sh")
    with open(vps.server.key_path, "w", newline="\n") as file:
        file.write(vps.run("cat /home/vpsdoctor-mcp/.ssh/id_ed25519"))
    vps.run("rm /home/vpsdoctor-mcp/.ssh/id_ed25519")
    vps.run("echo nginx > /opt/vpsdoctor-mcp/allowed_services.conf")

    # This version with the old scripts: the four tools of then still work, the rest say why not.
    status = vps.call("vps_status")
    assert status["services"] == {"nginx": "active"}
    assert any("0.2.1 or older" in problem for problem in status["problems"])
    vps.run("fail2ban-client set sshd banip 203.0.113.7")
    assert vps.call("vps_list_banned_ips")["total"] == 1
    assert vps.call("vps_unban_ip", answer=True, ip="203.0.113.7")["status"] == "done"
    assert vps.call("vps_restart_service", answer=True, service="nginx")["state"] == "active"
    for tool in ("vps_updates", "vps_timers"):
        vps.call(tool)
        assert "run install.sh again" in vps.error, tool
    assert "uid=" in vps.ssh("id")[1]  # the hole of 0.2.1

    vps.install()

    status = vps.call("vps_status")
    assert status["services"] == {"nginx": "active"}  # the list of the person, not the example
    assert not any("0.2.1" in problem for problem in status["problems"])
    assert vps.call("vps_timers")["timers"]
    assert "uid=" not in vps.ssh("id")[1]
    vps.run("! test -e /opt/vpsdoctor-mcp/install.sh")


def test_uninstalling_as_the_readme_says(new_vps):
    vps = new_vps()
    vps.install("--public-key", vps.public_key)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    commands = re.search(r"## Uninstalling.*?```bash\n(.*?)```", readme, re.S)[1]

    vps.run(f"set -e; {commands}")

    vps.run("sudo -n true && ! id vpsdoctor-mcp")
    assert vps.run("find / -xdev -name '*vpsdoctor*' -not -path '/proc/*'").strip() == ""


def test_the_source_has_unix_line_endings(vps):
    """A checkout on Windows used to give scripts that don't run on Linux."""
    vps.run(f"! grep -rl $'\\r' {SOURCE}")
