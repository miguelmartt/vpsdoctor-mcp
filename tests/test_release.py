"""What has to say the same thing in several places."""

import ipaddress
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vpsdoctor_mcp import __version__
from vpsdoctor_mcp.config import SETTINGS
from vpsdoctor_mcp.server import build_server

from .test_server import SERVER, talk

ROOT = Path(__file__).parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_version_is_the_same_everywhere():
    assert read("scripts/VERSION").strip() == __version__
    registry = json.loads(read("server.json"))
    assert registry["version"] == __version__
    assert [package["version"] for package in registry["packages"]] == [__version__]
    assert re.search(r"^## \[(.+?)\]", read("CHANGELOG.md"), re.M)[1] == __version__


def test_every_setting_is_documented():
    settings = set(SETTINGS)
    package = json.loads(read("server.json"))["packages"][0]
    assert {variable["name"] for variable in package["environmentVariables"]} == settings
    for document in (".env.example", "README.md", "README.es.md"):
        text = read(document)
        for setting in settings:
            assert setting in text, (document, setting)
    # And nothing is offered that the code does not read.
    offered = set(re.findall(r"^(?:# ?)?([A-Z_]+)=", read(".env.example"), re.M))
    assert offered <= settings | {f"{s}_{server}" for s in settings for server in ("WEB", "DB")}


@pytest.mark.parametrize("name", ["README.md", "README.es.md"])
def test_the_readme_has_every_tool_and_no_other(name):
    async def list_tools(client):
        return {tool.name for tool in (await client.list_tools()).tools}

    text = read(name)
    assert set(re.findall(r"`(vps_[a-z_]+)`", text)) == talk(
        build_server({"s": SERVER}), list_tools
    )


@pytest.mark.parametrize("name", ["README.md", "README.es.md", "CONTRIBUTING.md"])
def test_links_and_versions(name):
    text = read(name)
    here = "https://github.com/miguelmartt/vpsdoctor-mcp/"
    for link in re.findall(r"\]\(([^)]+)\)", text):
        path, _, anchor = link.partition("#")
        if link.startswith(here) and "/main/" in link:
            assert (ROOT / re.split("/(?:blob|tree)/main/", path)[1]).exists(), link
        elif not path:
            titles = re.findall(r"^#+ (.+)$", text, re.M)
            anchors = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles}
            assert anchor in anchors, link
        else:  # PyPI shows the README too, and there a relative link goes nowhere
            assert link.startswith("https://"), link
    assert set(re.findall(r"vpsdoctor-mcp@(v[\d.]+)", text)) <= {f"v{__version__}"}
    folders = set(re.findall(r"vpsdoctor-scripts[\w.-]*", text))
    assert folders <= {f"vpsdoctor-scripts-{__version__}"}


def test_both_readmes_have_the_same_parts():
    def shape(name):
        text = read(name)
        headings = [len(level) for level in re.findall(r"^(#+) ", text, re.M)]
        blocks = re.findall(r"^ *```\w*$", text, re.M)
        rows = [line.count("|") for line in text.splitlines() if line.startswith("|")]
        return headings, blocks, rows, len(re.findall(r"^ *- ", text, re.M))

    assert shape("README.md") == shape("README.es.md")


def test_the_registry_can_check_who_owns_the_package():
    name = json.loads(read("server.json"))["name"]
    assert f"<!-- mcp-name: {name} -->" in read("README.md")


def test_there_are_no_real_addresses():
    """Only private addresses and the ones kept for documentation, like 203.0.113.7."""
    git = shutil.which("git")
    listed = git and subprocess.run(
        [git, "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    if not listed or listed.returncode:
        pytest.skip("not a clone of the repository")
    for name in listed.stdout.split():
        if not (ROOT / name).is_file():
            continue
        for address in re.findall(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])", read(name)):
            assert not ipaddress.ip_address(address).is_global, (name, address)
