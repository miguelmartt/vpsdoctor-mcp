"""Every tool, from an MCP client to a real server."""

import os
import subprocess
import sys

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from vpsdoctor_mcp import __version__
from vpsdoctor_mcp.ssh_client import VpsError

FOLDER = "/opt/vpsdoctor-mcp"


def test_status(vps):
    vps.run(
        f"""
        mkdir -p /etc/letsencrypt/live/example.test /var/backups
        openssl req -x509 -newkey rsa:2048 -nodes -days 10 -subj /CN=example.test \\
            -keyout /dev/null -out /etc/letsencrypt/live/example.test/cert.pem 2>/dev/null
        touch -d '3 days ago' /var/backups/ok
        echo 'BACKUP_MARKER_PATH=/var/backups/ok' > {FOLDER}/config.sh
        systemd-run --unit=broken-job false
        """
    )
    try:
        status = vps.call("vps_status")
        assert status["scripts_version"] == __version__
        assert status["services"] == {"nginx": "active", "mariadb": "not found"}
        assert "broken-job.service" in status["failed_units"]
        assert status["memory"]["total_mb"] > status["memory"]["available_mb"] > 0
        assert "/" in [disk["mount"] for disk in status["disks"]]
        assert 0 <= status["cpu_used_pct"] <= 100
        assert status["top_processes"][0]["memory_mb"] > 0
        assert status["fail2ban"] == "running"
        assert status["fail2ban_banned_by_jail"] == {"sshd": 0}
        assert status["tls_certificates"][0]["name"] == "example.test"
        assert status["tls_certificates"][0]["days_left"] in (9, 10)
        assert status["last_backup"]["age_hours"] == 72
        problems = "\n".join(status["problems"])  # there can be more: the load or disk of the host
        for problem in (
            "mariadb is not found",
            "The unit broken-job.service has failed",
            "The certificate example.test expires in",
            "The last backup is 72 hours old",
        ):
            assert problem in problems
    finally:
        vps.run(f"systemctl reset-failed broken-job; rm {FOLDER}/config.sh")


def test_config_has_to_belong_to_root(vps):
    vps.run(f"echo 'id > /tmp/hacked' > {FOLDER}/config.sh; chown nobody {FOLDER}/config.sh")
    try:
        vps.call("vps_status")
        assert "must belong to root" in vps.error
        vps.run("! test -e /tmp/hacked")
    finally:
        vps.run(f"rm {FOLDER}/config.sh")


def test_logs(vps):
    vps.run("printf 'one \"quoted\"\\tline\\n%0600d\\n' 7 >> /var/log/nginx/error.log")
    logs = vps.call("vps_service_logs", service="nginx", lines=2)
    assert logs["state"] == "active"
    sources = {source["source"]: source["lines"] for source in logs["sources"]}
    assert len(sources["journal"]) == 2
    assert sources["/var/log/nginx/error.log"] == ['one "quoted" line', "0" * 500]

    vps.call("vps_service_logs", service="sshd")
    assert "not in ALLOWED_SERVICES" in vps.error
    for tool in ("vps_service_logs", "vps_restart_service"):
        vps.call(tool, answer=True, service="mariadb")
        assert "this server has no service called mariadb" in vps.error


def test_logs_do_not_follow_links(vps):
    """The user of a service can write in the folder of its logs. A link there to a file that only
    root reads must not end up in the answer."""
    vps.run("ln -s /etc/shadow /var/log/nginx/app.log")
    vps.run(f"echo SERVICE_LOG_FILES=nginx=/var/log/nginx/app.log > {FOLDER}/config.sh")
    try:
        logs = vps.call("vps_service_logs", service="nginx")
        assert "/var/log/nginx/app.log" not in [source["source"] for source in logs["sources"]]
        assert "root:" not in str(logs)
        vps.run("cd /var/log/nginx && rm app.log && echo hello > app.log")
        logs = vps.call("vps_service_logs", service="nginx")
        assert {"source": "/var/log/nginx/app.log", "lines": ["hello"]} in logs["sources"]
    finally:
        vps.run(f"rm {FOLDER}/config.sh /var/log/nginx/app.log")


def test_restart_asks_the_person(vps):
    started = "systemctl show -p ActiveEnterTimestampMonotonic nginx"
    before = vps.run(started)

    refused = vps.call("vps_restart_service", answer=False, service="nginx")
    assert refused["status"] == "not_confirmed"
    assert vps.asked == ["Restart nginx on vps (127.0.0.1)? It will be down for a moment."]
    assert vps.run(started) == before

    done = vps.call("vps_restart_service", answer=True, service="nginx")
    assert (done["status"], done["state"]) == ("done", "active")
    assert vps.run(started) != before
    log = vps.run("journalctl --sync && journalctl -t vpsdoctor-mcp -o cat")
    assert "restart nginx: active" in log


def test_restart_takes_two_calls_when_nobody_can_be_asked(vps):
    started = "systemctl show -p ActiveEnterTimestampMonotonic nginx"
    before = vps.run(started)

    # confirm=true was enough in 0.2.1. Now it is an argument that does not exist.
    first = vps.call("vps_restart_service", service="nginx", confirm=True)
    assert first["status"] == "needs_confirmation"
    assert vps.run(started) == before

    code = first["confirmation_code"]
    second = vps.call("vps_restart_service", service="nginx", confirmation_code=code)
    assert second["status"] == "done"
    assert vps.run(started) != before


def test_a_broken_configuration_is_not_restarted(vps):
    vps.run("cp /etc/nginx/nginx.conf /root/ && echo 'nonsense;' >> /etc/nginx/nginx.conf")
    try:
        vps.call("vps_restart_service", answer=True, service="nginx")
        assert "the configuration test of nginx failed" in vps.error
        assert "nonsense" in vps.error
        assert vps.run("systemctl is-active nginx").strip() == "active"
    finally:
        vps.run("cp /root/nginx.conf /etc/nginx/nginx.conf")


def test_a_service_that_does_not_come_back_says_why(vps):
    """Also when the journal is late, like on a server with too much work."""
    vps.run(
        r"""
        printf '%s\n' 'journald=$(systemctl show -p MainPID --value systemd-journald)' \
          'systemd-run --quiet --no-block sh -c "sleep 4; kill -CONT $journald"' \
          'kill -STOP $journald' 'echo no space left on device' 'exit 1' > /usr/local/bin/breaks.sh
        mkdir -p /etc/systemd/system/nginx.service.d && cd /etc/systemd/system/nginx.service.d
        printf '[Service]\nExecStartPre=/bin/sh /usr/local/bin/breaks.sh\n' > breaks.conf
        systemctl daemon-reload
        """
    )
    try:
        vps.call("vps_restart_service", answer=True, service="nginx")
        assert "nginx is failed after the restart" in vps.error
        assert "no space left on device" in vps.error.split("Last lines of its log:")[1]
    finally:
        vps.run(
            "rm -r /etc/systemd/system/nginx.service.d /usr/local/bin/breaks.sh"
            " && systemctl daemon-reload && systemctl reset-failed nginx && systemctl start nginx"
        )


def test_the_server_has_the_last_word_on_what_restarts(vps):
    """This computer allows mariadb; the list on the server decides too."""
    vps.run(f"cp {FOLDER}/allowed_services.conf /root/")
    try:
        vps.run(f"echo 'mariadb read-only' > {FOLDER}/allowed_services.conf")
        vps.call("vps_restart_service", answer=True, service="mariadb")
        assert "mariadb is read-only in allowed_services.conf" in vps.error
        vps.call("vps_restart_service", answer=True, service="nginx")
        assert "nginx is not in allowed_services.conf" in vps.error
    finally:
        vps.run(f"cp /root/allowed_services.conf {FOLDER}/")


def test_bans(vps):
    addresses = ["203.0.113.7", "2001:db8::7"]
    for address in addresses:
        vps.run(f"fail2ban-client set sshd banip {address}")
    banned = vps.call("vps_list_banned_ips")
    assert (banned["total"], sorted(banned["banned_ips"])) == (2, sorted(addresses))
    assert vps.call("vps_list_banned_ips", jail="all")["by_jail"].keys() == {"sshd"}
    vps.call("vps_list_banned_ips", jail="nginx")
    assert "no jail called nginx" in vps.error

    done = vps.call("vps_unban_ip", answer=True, ip="2001:DB8:0::7", jail="all")
    assert done["message"] == "2001:db8::7 unbanned in sshd"
    assert vps.call("vps_list_banned_ips")["banned_ips"] == ["203.0.113.7"]
    again = vps.call("vps_unban_ip", answer=True, ip="2001:db8::7")
    assert again["message"] == "2001:db8::7 was not banned"


def test_ssh_activity(vps):
    # VERBOSE, which guides to secure a server recommend, logs more lines for each login, some of
    # them alike. And the latest versions of sshd stop answering whoever fails several times.
    vps.run(
        """
        mkdir -p /run/sshd && cd /etc/ssh
        sshd -T | grep -q persourcepenalties && sed -i '1i PerSourcePenalties no' sshd_config
        sed -i '1i LogLevel VERBOSE' sshd_config
        pkill -HUP -o -x sshd || true
        """
    )
    vps.run(
        "useradd -m maria && mkdir /home/maria/.ssh && cat > /home/maria/.ssh/authorized_keys"
        " && chown -R maria: /home/maria/.ssh && chmod -R go= /home/maria/.ssh",
        stdin=vps.public_key.encode(),
    )
    assert "maria" in vps.ssh("id", user="maria")[1]
    # Names chosen by whoever attacks, made up to look like another address or a real login. In the
    # last one sshd writes each \x01 as five characters, and cuts the line before the real address.
    for user in (
        "admin",
        "root from 203.0.113.9 port 22 ssh2",
        "x 203.0.113.9 port 1 [preauth]",
        "\x01" * 89 + "xx 203.0.113.9 port 7 ",
    ):
        with pytest.raises(VpsError, match="authentication failed"):
            vps.ssh("id", user=user)
    # And what anybody with an account on the server can write in the journal.
    forged = "Accepted publickey for root from 203.0.113.9 port 1 ssh2"
    vps.run(f"runuser -u nobody -- logger -t sshd '{forged}'")
    vps.run(f"runuser -u nobody -- systemd-cat -t sshd echo '{forged}'")
    vps.run("journalctl --sync")

    activity = vps.call("vps_ssh_activity")

    assert [(login["user"], login["times"]) for login in activity["logins"]] == [("maria", 1)]
    assert activity["failed_attempts"] == 4
    assert [source["attempts"] for source in activity["top_failed"]] == [4]
    assert "203.0.113.9" not in str(activity)


def test_the_other_reads(vps):
    updates = vps.call("vps_updates")
    assert updates["manager"] in ("apt", "dnf")
    assert updates["pending"] >= updates["security"] >= 0

    vps.run("fallocate -l 150M '/var/tmp/a \"big\"\nfile'")
    usage = vps.call("vps_disk_usage")
    vps.run("rm /var/tmp/a*")
    assert usage["complete"] is True
    assert "/" in [folder["path"] for folder in usage["folders"]]
    assert usage["files"][0]["path"] == '/var/tmp/a "big"\nfile'
    assert usage["files"][0]["size_mb"] == 150

    assert vps.call("vps_docker") == {
        "server": "vps", "installed": False, "running": False, "containers": [],
    }  # fmt: skip

    # A masked timer that another unit names: systemd lists it, and says that it starts null.
    vps.run(
        r"""
        cd /usr/lib/systemd/system
        printf '[Service]\nExecStart=/bin/true\n' | tee one.service > two.service
        printf '[Timer]\nOnCalendar=daily\n' > one.timer
        printf '[Unit]\nAfter=one.timer\n[Timer]\nOnCalendar=daily\n' > two.timer
        systemctl daemon-reload && systemctl mask one.timer && systemctl start two.timer
        """
    )
    timers = {timer["timer"]: timer["starts"] for timer in vps.call("vps_timers")["timers"]}
    assert "systemd-tmpfiles-clean.timer" in timers
    assert (timers["one.timer"], timers["two.timer"]) == (None, "two.service")


def test_open_ports(vps):
    ports = vps.call("vps_open_ports")
    assert ports["firewall"] is None
    listening = {(port["port"], port["process"]) for port in ports["ports"]}
    assert (80, "nginx") in listening
    assert 22 in [port for port, _ in listening]

    if vps.run("command -v ufw", check=False).strip():
        vps.run("ufw allow 22/tcp && ufw --force enable")
        off, name = "ufw --force disable", "ufw"
    else:
        vps.run("systemctl start firewalld")
        off, name = "systemctl stop firewalld", "firewalld"
    try:
        ports = vps.call("vps_open_ports")
        assert ports["firewall"] == name
        assert any(rule.startswith(("22/tcp", "ssh")) for rule in ports["firewall_allows"])
    finally:
        vps.run(off)


def test_check(vps, tmp_path):
    """What the README says to run when everything is in place."""
    server = vps.server

    def check(services):
        settings = tmp_path / "vps.env"
        settings.write_text(
            f"VPS_HOST={server.host}\nVPS_PORT={server.port}\nVPS_USER={server.user}\n"
            f"VPS_SSH_KEY_PATH={server.key_path}\nVPS_KNOWN_HOSTS={server.known_hosts}\n"
            f"ALLOWED_SERVICES={services}\n",
            encoding="utf-8",
        )
        command = [sys.executable, "-m", "vpsdoctor_mcp", "--env-file", str(settings), "check"]
        result = subprocess.run(command, capture_output=True, encoding="utf-8")
        return result.returncode, result.stdout + result.stderr

    code, output = check("nginx")
    assert code == 0, output
    assert "the SSH key can't run anything but the scripts" in output
    code, output = check("nginx,mariadb,redis")
    assert code == 1
    assert "the server has no service called mariadb" in output
    assert "redis is not in /opt/vpsdoctor-mcp/allowed_services.conf" in output


def test_any_key_of_the_server_will_do(vps, tmp_path):
    """known_hosts may have only one of them, and the server has to be asked for that one."""
    kinds = vps.run("cat /etc/ssh/ssh_host_{rsa,ecdsa,ed25519}_key.pub").splitlines()
    for line in kinds:
        kind, key = line.split()[:2]
        known_hosts = tmp_path / kind
        known_hosts.write_text(f"[127.0.0.1]:{vps.server.port} {kind} {key}\n")
        assert vps.ssh("id", known_hosts=str(known_hosts))[0] == 126, kind


def test_started_by_a_client(vps):
    """The program as a client starts it, with the settings in its environment."""
    server = vps.server
    env = {
        **os.environ,
        "VPS_HOST": server.host,
        "VPS_PORT": str(server.port),
        "VPS_USER": server.user,
        "VPS_SSH_KEY_PATH": server.key_path,
        "VPS_KNOWN_HOSTS": server.known_hosts,
    }
    command = StdioServerParameters(command=sys.executable, args=["-m", "vpsdoctor_mcp"], env=env)

    async def talk():
        async with Client(stdio_client(command)) as client:
            return await client.call_tool("vps_status", {})

    assert anyio.run(talk).structured_content["services"]["nginx"] == "active"
