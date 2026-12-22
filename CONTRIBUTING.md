# Contributing

Issues and pull requests are welcome.

## Working on it

With [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra dev        # or, without uv: pip install -e ".[dev]" in a virtual environment
uv run pytest              # without a server: the tools, the SSH client, the command line, gate.sh
uv run ruff check . && uv run ruff format --check . && uv run mypy
shellcheck -x scripts/*.sh scripts/lib/*.sh
```

The tests that matter most install everything on a disposable server, with systemd, sshd, sudo, nginx and fail2ban, and use it through an MCP client. They need Docker and take a minute or two:

```bash
E2E_DISTRO=debian13 uv run pytest tests/e2e
```

The names of the distributions are in [`tests/e2e/conftest.py`](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/tests/e2e/conftest.py). CI runs them all.

## Adding a tool

1. Write `scripts/<name>.sh`, with only lowercase letters, numbers and `_` in the name. Start like the others: `#!/bin/bash -p`, `set -uo pipefail` and `lib/common.sh`. It prints one JSON object, and `fail "reason"` when it can't. It runs as root, so it checks its arguments even if Python has already done it, and it never runs anything that comes in them.
2. There is nothing to add to `install.sh`: it installs every script in the folder and writes the `sudo` rule for them.
3. Add the model of its answer to `src/vpsdoctor_mcp/models.py` and the tool to `src/vpsdoctor_mcp/server.py`. If it changes something on the server, it asks for a confirmation the same way as `vps_restart_service`.
4. Add it to both READMEs and write its tests, in `tests/e2e` too. A new setting also goes in `.env.example` and `server.json`; the tests say if one is missing.

Dependencies are chosen with care: `uv.lock` never takes a version published less than two weeks ago, and the actions in `.github/workflows` are pinned to a commit.

## Releasing a version

The version is in `src/vpsdoctor_mcp/__init__.py`, `scripts/VERSION`, `server.json` (twice), `CHANGELOG.md` and the commands of both READMEs. The tests check that they agree. Then, a `vX.Y.Z` tag and its release on GitHub.

`publish.yml` puts a release on PyPI and in the [MCP registry](https://registry.modelcontextprotocol.io). It only runs by hand, and it needs one thing the first time: on PyPI, in [Publishing](https://pypi.org/manage/account/publishing/), a pending trusted publisher for the project `vpsdoctor-mcp`, with owner `miguelmartt`, repository `vpsdoctor-mcp`, workflow `publish.yml` and environment `pypi`. After that:

```bash
gh workflow run publish.yml --ref vX.Y.Z
```

## Reporting security issues

If it can be abused, don't write the details in an issue: open one that only says you have found something, and we will agree on a private way to talk about it. Never include real addresses, server names or credentials, in reports or in tests.
