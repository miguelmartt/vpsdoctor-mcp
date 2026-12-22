"""What can be tried of the scripts without a server. The rest is in tests/e2e."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
# Not whatever "bash" is first in the PATH: on Windows that can be the one of WSL.
BASH = (
    shutil.which("bash", path=r"C:\Program Files\Git\bin")
    if os.name == "nt"
    else shutil.which("bash")
)
# The scripts are for servers: the bash of macOS is the 3.2, from 2007.
VERSION = BASH and subprocess.check_output([BASH, "-c", "echo $BASH_VERSINFO"], text=True)
needs_bash = pytest.mark.skipif(int(VERSION or 0) < 4, reason="needs bash 4 or later")


def bash(command, **environment):
    return subprocess.run(
        [BASH, "-c", command], cwd=SCRIPTS, capture_output=True, encoding="utf-8",
        env={**os.environ, **environment},
    )  # fmt: skip


@needs_bash
@pytest.mark.parametrize(
    "request_",
    [
        "id",
        "sudo -n /bin/bash",
        "sudo /opt/vpsdoctor-mcp/snapshot.sh",
        "sudo -n -u nobody /opt/vpsdoctor-mcp/snapshot.sh",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh;id",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh `id`",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh $(id)",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh > /tmp/x",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh\nid",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh 'a b'",
        "sudo -n /opt/vpsdoctor-mcp/snapshot.sh *",
        " sudo -n /opt/vpsdoctor-mcp/snapshot.sh",
        "",
    ],
)
def test_the_gate_only_understands_one_kind_of_request(request_):
    result = bash("bash ./gate.sh", SSH_ORIGINAL_COMMAND=request_)
    assert result.returncode == 126
    assert "this key only runs the vpsdoctor-mcp scripts" in json.loads(result.stderr)["error"]


@needs_bash
@pytest.mark.parametrize("name", ["gate.sh", "missing.sh"])
def test_the_gate_only_runs_the_scripts_that_are_there(name):
    result = bash("bash ./gate.sh", SSH_ORIGINAL_COMMAND=f"sudo -n /opt/vpsdoctor-mcp/{name}")
    assert result.returncode == 126
    assert f"{name} is not installed on this server" in json.loads(result.stderr)["error"]


# common.sh fixes the PATH to the one of a server; the functions tried here need nothing from it.
COMMON = "source ./lib/common.sh; "


@needs_bash
def test_text_becomes_a_json_string():
    text = 'quote " slash \\ line\nbreak\ttab \x07bell \x1b[31mcolour ñ €'
    result = bash(COMMON + 'json_str "$TEXT"', TEXT=text)
    assert json.loads(result.stdout) == 'quote " slash \\ line\nbreak tab bell [31mcolour ñ €'


@needs_bash
def test_numbers_are_checked():
    for value, valid in (("0", 1), ("08", 1), ("", 0), ("-1", 0), ("1.5", 0), ("a[$(id)]", 0)):
        result = bash(COMMON + 'is_uint "$VALUE" && echo yes; uint_or_null "$VALUE"', VALUE=value)
        assert result.stdout.split() == (["yes", str(int(value))] if valid else ["null"]), value


@needs_bash
def test_the_list_of_services(tmp_path):
    (tmp_path / "list").write_bytes(
        b"# comment\nnginx\r\ndocker:web   # with a comment\n\n  redis read-only\nmysql only-logs\n"
        b"bad;name\n-H\nlast"
    )
    listed = 'SERVICES_FILE="$LIST"; '
    environment = {"LIST": (tmp_path / "list").as_posix()}
    result = bash(COMMON + listed + "listed_services", **environment)
    assert result.stdout.splitlines() == [
        "nginx full",
        "docker:web full",
        "redis read-only",
        "mysql read-only",  # anything after the name is read-only: a typo never allows a restart
        "last full",
    ]
    for name, mode in (("nginx", "full"), ("redis", "read-only"), ("ngin", ""), (".*", "")):
        assert (
            bash(COMMON + listed + f"service_mode '{name}'", **environment).stdout.strip() == mode
        )


@needs_bash
def test_log_lines_are_limited():
    count = 'read_lines < <(printf "%0600d\\n" {1..100}); echo "$json_lines"; echo "$truncated"'
    lines, truncated = bash(COMMON + count).stdout.splitlines()
    lines = json.loads(lines)
    assert truncated == "true"
    assert 20 < len(lines) < 40 and all(len(line) == 500 for line in lines)
    few = bash(COMMON + 'read_lines < <(echo one; echo two); echo "$json_lines $truncated"')
    assert few.stdout.strip() == '["one","two"] false'


def test_every_script_follows_the_same_rules():
    names = {path.name for path in SCRIPTS.glob("*.sh")} - {"install.sh", "gate.sh"}
    for name in names:
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        assert text.startswith("#!/bin/bash -p\n"), name  # ignores what the caller's shell sets
        assert '. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"' in text, name
        assert re.fullmatch(r"[a-z0-9_]+\.sh", name)  # the only names gate.sh lets through
    source = (SCRIPTS.parent / "src" / "vpsdoctor_mcp" / "server.py").read_text(encoding="utf-8")
    assert names == set(re.findall(r'"([a-z_]+\.sh)"', source))  # none is missing or unused
