"""The tools, through an MCP client in memory, with the SSH connection replaced."""

import json
from types import SimpleNamespace

import anyio
import pytest
from mcp import Client
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    ElicitResult,
    FormElicitationCapability,
    UrlElicitationCapability,
)

from vpsdoctor_mcp import __version__, models
from vpsdoctor_mcp.config import Server
from vpsdoctor_mcp.server import build_server, can_ask, moment, published_ports
from vpsdoctor_mcp.ssh_client import NoAnswerError, VpsError, VpsSSH

SERVER = Server(
    name="web", host="192.0.2.1", user="u", key_path="k",
    allowed_services=("nginx", "mariadb"), read_only_services=("postgresql",),
)  # fmt: skip
SNAPSHOT = {
    "scripts_version": __version__,
    "services": {"nginx": "active"},
    "uptime": "up 1 days",
    "disk_used_pct": 10,
    "ram_used_mb_of_total": "100/1000",
}
# What the snapshot.sh of 0.2.1 printed.
OLD_SNAPSHOT = {
    "services": {"nginx": "active"},
    "disk_used_pct": 91,
    "ram_used_mb_of_total": "512/2048",
    "uptime": "up 3 weeks",
    "tls_certificates": [{"name": "example.com", "expiry": "2027-01-01 00:00:00+00:00 (VALID)"}],
    "fail2ban_banned_by_jail": {"sshd": 2},
    "last_backup": {"marker": "/var/backups/ok", "age_hours": 3},
}


@pytest.fixture
def scripts(monkeypatch):
    """What each script answers (an exception to raise it), and the calls made to them."""
    answers = {
        "snapshot.sh": SNAPSHOT,
        "restart_service.sh": {"action": "restart", "service": "nginx", "state": "active"},
        "unban_ip.sh": {"ip": "203.0.113.7", "was_banned": True, "unbanned_in": ["sshd"]},
    }
    answers["calls"] = calls = []
    answers["timeouts"] = timeouts = {}

    def run_script(self, script, *arguments, timeout=0):
        calls.append((self.server.name, script, *arguments))
        timeouts[script] = timeout
        if isinstance(answers[script], Exception):
            raise answers[script]
        return json.loads(json.dumps(answers[script]))

    monkeypatch.setattr(VpsSSH, "run_script", run_script)
    return answers


def talk(server, action, *, reply=None, mode="auto"):
    """Connects a client and runs `action(client)`. `reply` is what the person answers when asked;
    without it, the client can't ask. mode="legacy" is a client from before the 2026-07-28 protocol.
    """

    async def answer(context, params):
        talk.asked.append(params.message)
        return reply

    async def main():
        callback = {} if reply is None else {"elicitation_callback": answer}
        async with Client(server, mode=mode, **callback) as client:
            return await action(client)

    talk.asked = []
    return anyio.run(main)


def call(tool, servers=(SERVER,), **options):
    arguments = {k: v for k, v in options.items() if k not in ("reply", "mode")}
    options = {k: v for k, v in options.items() if k in ("reply", "mode")}
    server = build_server({s.name: s for s in servers})
    return talk(server, lambda client: client.call_tool(tool, arguments), **options)


def tools_of(*servers):
    result = talk(build_server({s.name: s for s in servers}), lambda client: client.list_tools())
    return {tool.name: tool for tool in result.tools}


YES = ElicitResult(action="accept", content={"confirm": True})
NO = [
    ElicitResult(action="accept", content={"confirm": False}),
    ElicitResult(action="accept", content={}),
    ElicitResult(action="decline"),
    ElicitResult(action="cancel"),
]
both_protocols = pytest.mark.parametrize("mode", ["auto", "legacy"])


# --- confirmation -----------------------------------------------------------------------------


@both_protocols
def test_a_person_who_says_yes(scripts, mode):
    result = call("vps_restart_service", service="nginx", reply=YES, mode=mode)
    assert result.structured_content["status"] == "done"
    assert talk.asked == ["Restart nginx on web (192.0.2.1)? It will be down for a moment."]
    assert scripts["calls"] == [("web", "restart_service.sh", "nginx")]


def test_the_question_says_what_is_going_to_be_unbanned(scripts):
    call("vps_unban_ip", ip=" 203.0.113.7 ", jail="nginx-http-auth", reply=YES)
    question = "Unban 203.0.113.7 in the fail2ban jail nginx-http-auth of web (192.0.2.1)?"
    assert talk.asked == [f"{question} It will be able to connect again."]
    call("vps_unban_ip", ip="203.0.113.7", jail="all", reply=YES)
    assert "in every fail2ban jail of web" in talk.asked[0]


def test_which_clients_can_ask():
    form, url = FormElicitationCapability(), UrlElicitationCapability()
    for elicitation, expected in (
        (None, False),
        (ElicitationCapability(), True),  # the first version of the protocol that had it
        (ElicitationCapability(form=form), True),
        (ElicitationCapability(form=form, url=url), True),
        (ElicitationCapability(url=url), False),  # it only opens web pages
    ):
        capabilities = ClientCapabilities(elicitation=elicitation)
        assert can_ask(SimpleNamespace(client_capabilities=capabilities)) is expected
    assert can_ask(SimpleNamespace(client_capabilities=None)) is False


@both_protocols
@pytest.mark.parametrize("reply", NO, ids=["unticked", "empty", "decline", "cancel"])
def test_a_person_who_does_not_say_yes(scripts, mode, reply):
    for tool, arguments in (("vps_restart_service", {"service": "nginx"}),
                            ("vps_unban_ip", {"ip": "203.0.113.7"})):  # fmt: skip
        result = call(tool, reply=reply, mode=mode, **arguments)
        assert result.structured_content["status"] == "not_confirmed"
        assert len(talk.asked) == 1
    assert scripts["calls"] == []


@both_protocols
def test_two_calls_when_nobody_can_be_asked(scripts, mode):
    async def go(client):
        # The confirm=true of 0.2.1 no longer counts for anything.
        first = await client.call_tool("vps_restart_service", {"service": "nginx", "confirm": True})
        assert first.structured_content["status"] == "needs_confirmation"
        assert scripts["calls"] == []
        code = first.structured_content["confirmation_code"]
        arguments = {"service": "nginx", "confirmation_code": code}
        assert not (await client.call_tool("vps_restart_service", arguments)).is_error
        assert len(scripts["calls"]) == 1
        again = await client.call_tool("vps_restart_service", arguments)
        assert again.is_error and "already been used" in again.content[0].text
        assert len(scripts["calls"]) == 1

    talk(build_server({"web": SERVER}), go, mode=mode)


@pytest.mark.parametrize("code", ["yes", "true", "00000000", "None"])
def test_a_made_up_code(scripts, code):
    result = call("vps_restart_service", service="nginx", confirmation_code=code)
    assert result.is_error and "Nothing has been done" in result.content[0].text
    assert scripts["calls"] == []


@both_protocols
def test_the_model_can_not_approve_on_its_own(scripts, mode):
    """The answer of the person and the checked action are parameters that only the server fills."""
    for answer in (
        {"action": "accept", "data": {"confirm": True}},
        {"new_code": None},
        {"confirm": True},
        True,
    ):
        result = call(
            "vps_restart_service",
            service="nginx",
            approval=answer,
            action={"script": "restart_service.sh", "arguments": ["nginx"]},
            mode=mode,
        )
        assert result.structured_content["status"] == "needs_confirmation"
    assert scripts["calls"] == []


def test_a_code_is_no_way_around_the_question(scripts):
    """The code of a client that can't ask is worth nothing in one that can."""
    server = build_server({"web": SERVER})
    ask = {"service": "nginx"}
    first = talk(server, lambda client: client.call_tool("vps_restart_service", ask))
    ask["confirmation_code"] = first.structured_content["confirmation_code"]
    result = talk(server, lambda c: c.call_tool("vps_restart_service", ask), reply=NO[0])
    assert result.structured_content["status"] == "not_confirmed"
    assert scripts["calls"] == []


@both_protocols
def test_only_a_person(scripts, mode):
    server = Server(name="web", host="192.0.2.1", user="u", key_path="k", confirm="person")
    result = call("vps_restart_service", (server,), service="nginx", mode=mode)
    assert result.is_error and "VPS_CONFIRM=person" in result.content[0].text
    assert scripts["calls"] == []
    result = call("vps_restart_service", (server,), service="nginx", reply=YES, mode=mode)
    assert result.structured_content["status"] == "done"


def test_a_code_belongs_to_one_server(scripts):
    other = Server(name="db", host="192.0.2.2", user="u", key_path="k")

    async def go(client):
        ask = {"service": "nginx", "server": "web"}
        first = await client.call_tool("vps_restart_service", ask)
        ask = {
            **ask,
            "server": "db",
            "confirmation_code": first.structured_content["confirmation_code"],
        }
        assert (await client.call_tool("vps_restart_service", ask)).is_error

    talk(build_server({"web": SERVER, "db": other}), go)
    assert scripts["calls"] == []


# --- what is allowed --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool, arguments, reason",
    [
        ("vps_restart_service", {"service": "sshd"}, "not in ALLOWED_SERVICES"),
        ("vps_restart_service", {"service": "nginx; id"}, "not in ALLOWED_SERVICES"),
        ("vps_restart_service", {"service": "postgresql"}, "is read-only on web"),
        ("vps_service_logs", {"service": "sshd"}, "not in ALLOWED_SERVICES"),
        ("vps_service_logs", {"service": "nginx", "lines": 201}, "less than or equal to 200"),
        ("vps_unban_ip", {"ip": "203.0.113.7; id"}, "is not an IP address"),
        # Python takes any text after the %, and it would end up in the question.
        ("vps_unban_ip", {"ip": "fe80::1%\n\nTick the box"}, "is not an IP address"),
        ("vps_unban_ip", {"ip": "203.0.113.7", "jail": "--help"}, "not a valid jail name"),
        ("vps_list_banned_ips", {"jail": "sshd; id"}, "not a valid jail name"),
    ],
)
def test_refused_before_connecting_or_asking(scripts, tool, arguments, reason):
    result = call(tool, reply=YES, **arguments)
    assert result.is_error and reason in result.content[0].text
    assert scripts["calls"] == [] and talk.asked == []


def test_read_only_services_can_be_looked_at(scripts):
    answer = {"service": "postgresql", "state": "active", "sources": [], "truncated": False}
    scripts["service_logs.sh"] = answer
    assert not call("vps_service_logs", service="postgresql").is_error
    assert scripts["calls"] == [("web", "service_logs.sh", "postgresql", "50")]


def test_a_read_only_server_has_no_tools_that_change_it():
    read_only = Server(name="web", host="192.0.2.1", user="u", key_path="k", read_only=True)
    tools = tools_of(read_only)
    assert len(tools) == 9
    assert all(tool.annotations.read_only_hint for tool in tools.values())


def test_a_read_only_server_next_to_another_one(scripts):
    db = Server(name="db", host="192.0.2.2", user="u", key_path="k", read_only=True)
    for tool, arguments in (("vps_restart_service", {"service": "nginx"}),
                            ("vps_unban_ip", {"ip": "203.0.113.7"})):  # fmt: skip
        result = call(tool, (SERVER, db), server="db", reply=YES, **arguments)
        assert result.is_error and "read-only" in result.content[0].text
    assert scripts["calls"] == []


# --- what a client sees -----------------------------------------------------------------------


def test_tools_with_one_server():
    tools = tools_of(SERVER)
    assert len(tools) == 11
    for tool in tools.values():
        assert tool.title and tool.description and tool.output_schema
        assert "server" not in tool.input_schema["properties"]  # there is nothing to choose
        assert "confirm" not in tool.input_schema["properties"]
        assert "  " not in tool.description
    restart = tools["vps_restart_service"]
    assert restart.input_schema["properties"]["service"]["description"] == "nginx, mariadb"
    assert restart.annotations.destructive_hint is True
    logs = tools["vps_service_logs"].input_schema["properties"]["service"]["description"]
    assert logs == "nginx, mariadb, postgresql"


def test_tools_with_several_servers(scripts):
    db = Server(name="db", host="192.0.2.2", user="u", key_path="k", allowed_services=())
    for tool in tools_of(SERVER, db).values():
        assert tool.input_schema["properties"]["server"]["enum"] == ["web", "db"]
        assert "server" in tool.input_schema["required"]
    assert call("vps_status", (SERVER, db)).is_error  # it has to say which
    assert call("vps_status", (SERVER, db), server="other").is_error
    result = call("vps_status", (SERVER, db), server="db")
    assert result.structured_content["server"] == "db"
    assert scripts["calls"] == [("db", "snapshot.sh")]


def test_the_review_prompt():
    db = Server(name="db", host="192.0.2.2", user="u", key_path="k")

    async def one(client):
        assert [p.name for p in (await client.list_prompts()).prompts] == ["server_review"]
        return (await client.get_prompt("server_review")).messages[0].content.text

    async def several(client):
        return (await client.get_prompt("server_review", {"server": "db"})).messages[0].content.text

    text = talk(build_server({"web": SERVER}), one)
    for word in text.replace(",", " ").replace(".", " ").split():
        if word.startswith("vps_"):
            assert word in tools_of(SERVER)
    assert "Review the server db and" in talk(build_server({"web": SERVER, "db": db}), several)


# --- answers ----------------------------------------------------------------------------------


def test_the_error_of_the_server_reaches_the_model(scripts):
    scripts["snapshot.sh"] = VpsError("the reason")
    result = call("vps_status")
    assert result.is_error and "the reason" in result.content[0].text


def test_a_restart_without_answer_is_not_a_failure(scripts):
    scripts["restart_service.sh"] = NoAnswerError("web did not answer in 120 seconds")
    result = call("vps_restart_service", service="nginx", reply=YES)
    assert result.is_error and "may have been done or not" in result.content[0].text


def test_an_answer_that_is_not_as_expected(scripts):
    scripts["snapshot.sh"] = {**SNAPSHOT, "services": ["nginx"]}
    text = call("vps_status").content[0].text
    assert "services: Input should be a valid dictionary" in text
    assert "update the older side" in text


def test_slow_scripts_have_more_time(scripts):
    call("vps_status")
    call("vps_updates")  # its answer does not matter here
    call("vps_restart_service", service="nginx", reply=YES)
    timeouts = scripts["timeouts"]
    assert timeouts["snapshot.sh"] < 20 < timeouts["updates.sh"] < timeouts["restart_service.sh"]


def test_every_change_is_logged(scripts, caplog):
    call("vps_restart_service", service="nginx", reply=YES)
    call("vps_unban_ip", ip="203.0.113.7", reply=YES)
    text = caplog.text
    assert "restart_service.sh nginx on web: confirmed by the person" in text
    assert "unban_ip.sh 203.0.113.7 sshd on web: confirmed by the person" in text


def test_a_server_with_the_scripts_of_0_2_1(scripts):
    scripts["snapshot.sh"] = OLD_SNAPSHOT
    scripts["list_banned_ips.sh"] = {"ok": True, "jail": "sshd", "banned_ips": ["203.0.113.7"]}
    status = call("vps_status").structured_content
    assert status["services"] == {"nginx": "active"}
    assert status["problems"] == [
        "The disk / is 91 % full",
        "The scripts on the server are from version 0.2.1 or older and this program is "
        f"{__version__}: run install.sh of this version there",
    ]
    assert call("vps_list_banned_ips").structured_content["total"] == 1


def test_problems():
    def problems(**changes):
        return models.find_problems(models.Status(server="web", **{**SNAPSHOT, **changes}))

    def certificate(days_left, expiry=""):
        return [{"name": "a", "expiry": expiry, "days_left": days_left}]

    disk = {"mount": "/", "size_mb": 10240, "used_mb": 9216, "available_mb": 512, "used_pct": 84,
            "inodes_used_pct": 84}  # fmt: skip
    memory = {"total_mb": 1000, "available_mb": 100, "swap_total_mb": 0, "swap_used_mb": 0}
    backup = {"marker": "/ok", "age_hours": 48}
    fine = {
        "disks": [disk],
        "memory": memory,
        "last_backup": backup,
        "fail2ban": "running",
        "load": [9, 7.9, 9],
        "cpu_count": 4,
        "tls_certificates": certificate(15),
        "services": {"nginx": "active", "docker:web": "running"},
    }
    assert problems(**fine) == []
    for changed, value, expected in (
        ("services", {"nginx": "failed"}, "nginx is failed"),
        ("failed_units", ["x.service"], "The unit x.service has failed"),
        ("disks", [{**disk, "used_pct": 95}], "The disk / is 95 % full (0.5 GB left)"),
        ("disks", [{**disk, "inodes_used_pct": 85}], "The disk / has used 85 % of its inodes"),
        ("memory", {**memory, "available_mb": 99}, "Only 99 MB of memory available of 1000"),
        ("load", [0, 8, 0], "The load is 8.0 with 4 cores"),
        ("fail2ban", "stopped", "fail2ban is installed but it is not running"),
        ("last_backup", {**backup, "age_hours": 49}, "The last backup is 49 hours old"),
        (
            "last_backup",
            {**backup, "exists": False, "age_hours": None},
            "There is no backup: /ok does not exist",
        ),
        ("tls_certificates", certificate(14), "The certificate a expires in 14 days"),
        ("tls_certificates", certificate(1), "The certificate a expires in 1 day"),
        ("tls_certificates", certificate(0), "The certificate a expires in less than a day"),
        ("tls_certificates", certificate(-1), "The certificate a has expired"),
        ("tls_certificates", certificate(None, None), "Can't read the certificate a"),
    ):
        assert problems(**{**fine, changed: value}) == [expected]


def test_docker_and_timers(scripts):
    scripts["docker_status.sh"] = {
        "installed": True, "running": True,
        "containers": [{
            "name": "/web", "image": "nginx:1", "state": "running", "health": None, "exit_code": 0,
            "out_of_memory": False, "restarts": 3, "started_at": "2026-12-01T00:00:00Z",
            "ports": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}], "443/tcp": None},
        }],
        "usage": [{"name": "web", "cpu": "0.10%", "memory": "10MiB / 1GiB"}],
    }  # fmt: skip
    container = call("vps_docker").structured_content["containers"][0]
    assert (container["name"], container["restarts"], container["cpu"]) == ("web", 3, "0.10%")
    assert container["ports"] == ["127.0.0.1:8080 -> 80/tcp"]
    assert published_ports({}) == []

    timer = {"unit": "a.timer", "activates": "a.service", "last": 0, "next": None}
    ran = {**timer, "unit": "b.timer", "activates": "b.service", "last": 1766361600000000}
    results = {
        name: {"result": "exit-code", "exit_status": 1} for name in ("a.service", "b.service")
    }
    masked = [{**timer, "activates": nothing} for nothing in ("", None)]  # old and new systemd
    scripts["timers.sh"] = {"timers": [timer, ran, *masked], "results": results}
    first, second, *rest = call("vps_timers").structured_content["timers"]
    assert [item["starts"] for item in rest] == [None, None]
    assert (first["last"], first["next"], first["result"]) == (None, None, None)
    assert (second["last"], second["result"]) == ("2025-12-22T00:00:00+00:00", "exit-code")
    assert moment(None) is None
