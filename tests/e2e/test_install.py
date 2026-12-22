"""install.sh: what it leaves on the server, updating, and what it refuses to do."""

import re
import subprocess

import paramiko
import pytest

from vpsdoctor_mcp.ssh_client import VpsError, VpsSSH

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
    home = "/home/vpsdoctor-mcp"
    for path in (
        "/opt/vpsdoctor-mcp/snapshot.sh",
        f"{home}/.ssh/authorized_keys",
        f"{home}/.ssh/authorized_keys2",
        f"{home}/.bashrc",
    ):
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

    assert "Keeping the SSH keys it already has: 1" in output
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
    vps.run(f"chmod o+w {SOURCE}/lib")
    assert "anybody on this server can write in /root/scripts/lib" in vps.install(check=False)
    vps.run(f"chmod o-w {SOURCE}/lib && touch {SOURCE}/My-Own.sh")
    assert "My-Own.sh: only lowercase letters" in vps.install(check=False)
    vps.run("! test -e /opt/vpsdoctor-mcp && ! test -e /etc/sudoers.d/vpsdoctor-mcp")
    vps.run("! id vpsdoctor-mcp")


def test_it_warns_when_sshd_will_not_let_the_user_in(vps):
    vps.run("cp /etc/ssh/sshd_config /root/ && mkdir -p /run/sshd")
    try:
        assert "WARNING" not in vps.install()
        for line, blocked in (
            ("AllowUsers root", True),
            ("AllowUsers root vpsdoctor-*", False),
            ("AllowGroups root", True),
            ("DenyUsers vpsdoctor-mcp", True),
            ("PubkeyAuthentication no", True),
            ("AuthorizedKeysFile /etc/ssh/keys/%u", True),
            ("AuthorizedKeysFile /etc/ssh/keys/%u %h/.ssh/authorized_keys", False),
        ):
            vps.run(f"cp /root/sshd_config /etc/ssh/ && sed -i '1i {line}' /etc/ssh/sshd_config")
            output = vps.install()
            assert ("WARNING: sshd will not let" in output) == blocked, line
            assert (line in output) == blocked
    finally:
        vps.run("cp /root/sshd_config /etc/ssh/sshd_config")


def install_0_2_1(vps):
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


def test_updating_a_server_with_0_2_1(new_vps):
    vps = new_vps()
    install_0_2_1(vps)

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


def new_key(vps, folder, name):
    """Another key: its file on this computer, and its public part."""
    vps.run(f"ssh-keygen -q -t ed25519 -N '' -C {name} -f /root/{name}")
    file = folder / name
    file.write_text(vps.run(f"cat /root/{name}"), newline="\n")
    return str(file), vps.run(f"cat /root/{name}.pub").strip()


def test_updating_takes_away_what_the_old_key_could_leave(new_vps, tmp_path):
    """With 0.2.1, whoever had the key could run commands as its user, and stay in other ways."""
    vps = new_vps()
    install_0_2_1(vps)
    by_hand, by_hand_public = new_key(vps, tmp_path, "by-hand")
    hidden, hidden_public = new_key(vps, tmp_path, "hidden")
    vps.run(
        f"""
        cd /home/vpsdoctor-mcp
        echo 'echo PLANTED' > .bashrc
        echo 'LD_PRELOAD=/tmp/planted.so' > .pam_environment
        mkdir -p .config/systemd/user .cache /var/lib/systemd/linger
        touch .config/systemd/user/planted.service /var/lib/systemd/linger/vpsdoctor-mcp
        echo '{by_hand_public}' >> .ssh/authorized_keys
        echo 'environment="A=1" {hidden_public}' >> .ssh/authorized_keys
        echo '{hidden_public}' > .ssh/authorized_keys2
        ln -s /etc/shadow .ssh/authorized_keys.new
        echo '@daily id' | crontab -u vpsdoctor-mcp -
        echo id | runuser -u vpsdoctor-mcp -- at noon tomorrow
        mkdir config && echo one > .ssh/config && echo another > crontab
        touch "$(printf '\\033[2Jhidden')" && chmod 666 .ssh/id_ed25519.pub
        chown -hR vpsdoctor-mcp: .
        """
    )
    # A program that puts its crontab back all the time. One starts now, and another one halfway
    # through install.sh, when it calls visudo, like somebody who comes in with the old key.
    vps.run(
        r"""
        mv /usr/sbin/visudo /usr/sbin/visudo.real
        printf '%s\n' '#!/bin/bash' \
          "systemd-run --uid=vpsdoctor-mcp sh -c 'while :; do echo @daily id | crontab -; done'" \
          'sleep 1; exec -a visudo /usr/sbin/visudo.real "$@"' > /usr/sbin/visudo
        chmod 755 /usr/sbin/visudo && visudo --version
        """
    )
    assert "PLANTED" in vps.ssh("id")[1]
    assert "uid=" in vps.ssh("id", key_path=hidden)[1]

    output = vps.install()

    vps.run('! pgrep -u vpsdoctor-mcp && ! crontab -l -u vpsdoctor-mcp && test -z "$(atq)"')
    vps.run("! test -e /var/lib/systemd/linger/vpsdoctor-mcp")
    found = "crontab at-job-1 .bashrc .config .pam_environment authorized_keys.new authorized_keys2"
    found += r" config config.2 crontab.2 crontab.2.2 $'\E[2Jhidden'"
    said = re.search(r"had these, and install.sh had not put them there: (.*)", output)[1]
    assert sorted(said.split()) == sorted(found.split())
    assert "\x1b" not in output
    kept = vps.run(
        "cd /home/vpsdoctor-mcp/set-aside-* && cat config.2 crontab.2 crontab crontab.2.2"
    )
    assert kept.split("\n") == ["one", "another", "@daily id", "@daily id", ""]
    assert "had 2 key(s) that install.sh had not put there" in output
    left = vps.run("ls -A /home/vpsdoctor-mcp /home/vpsdoctor-mcp/.ssh").split()
    left = [name for name in left if not name.startswith(("set-aside-", "/"))]
    assert left == [".ssh", "authorized_keys", "id_ed25519.pub"]
    for key in (vps.server.key_path, by_hand):  # a key somebody added by hand still works
        code, answer, errors = vps.ssh(STATUS, key_path=key)
        assert (code, answer[:1], errors) == (0, "{", "")
        assert vps.ssh("id", key_path=key)[:2] == (126, "")
    with pytest.raises(VpsError, match="authentication failed"):
        vps.ssh("id", key_path=hidden)
    vps.run("grep -q ^root: /etc/shadow && ! grep -q gate.sh /etc/shadow")
    assert vps.run("stat -c %a /home/vpsdoctor-mcp/.ssh/id_ed25519.pub") == "644\n"
    vps.run("mv /usr/sbin/visudo.real /usr/sbin/visudo")
    assert "WARNING" not in vps.install()


def test_an_account_that_was_already_there_keeps_its_files(new_vps, tmp_path):
    vps = new_vps()
    own, own_public = new_key(vps, tmp_path, "own")
    vps.run(
        f"""
        useradd -m -s /bin/bash maria && cd /home/maria && install -d -o maria -m 700 .ssh
        cp /root/own .ssh/id_ed25519 && cp /root/own.pub .ssh/id_ed25519.pub
        echo '{own_public}' > .ssh/authorized_keys && chown -R maria: .ssh
        """
    )
    look = "cd /home/maria && find . ! -name authorized_keys ! -name 'vpsdoctor-mcp*'"
    look += " ! -path ./.ssh -printf '%p %u %m %s %t\\n' | sort; getent passwd maria"
    before = vps.run(look)

    output = vps.install(env="SVC_USER=maria")  # it creates a key, and not where hers is
    assert "/home/maria/.ssh/vpsdoctor-mcp" in output
    assert "has 1 more key(s), without the limits of this one" in output
    vps.install("--public-key", vps.public_key, env="SVC_USER=maria")

    assert vps.run(look) == before
    assert "uid=" in vps.ssh("id", user="maria", key_path=own)[1]
    assert vps.ssh(STATUS, user="maria")[0] == 0
    assert "uid=" not in vps.ssh("id", user="maria")[1]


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
