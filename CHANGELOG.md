# Changelog

All notable changes to this project are documented here.

## [0.3.0] - 2026-12-22

Changes to the server now need a real confirmation, the SSH key can do nothing
but run the scripts, and there are seven new read-only tools. Update the
program and also the scripts on the server: the README explains how, under
[Updating](https://github.com/miguelmartt/vpsdoctor-mcp#updating).

### What changes if you come from 0.2.1

- **`confirm=true` no longer counts.** The README said that restarting a
  service or unbanning an address always took two calls, but a model that sent
  `confirm=true` in the first one went straight ahead. Now the client asks the
  person, if it can (MCP elicitation). If it can't, the first call changes
  nothing and returns a code that works once, for five minutes and only for
  that change.
- **The SSH key only runs the scripts.** Until now it could run any command as
  its user, and even rewrite its own `authorized_keys`. If you used that key
  for something else, give that its own.
- **`install.sh` undoes what the old key could have left behind to come back.**
  In the home folder of its user only the keys stay, all of them tied to the
  scripts. Anything else goes to a `set-aside-…` folder, scheduled jobs
  included, and the installer says what it has moved. If somebody else may have
  had the key, delete it from `authorized_keys` and install a new one.
- **The `sudo` rule lists the scripts one by one.** It used to cover any `.sh`
  file in the folder. If you added one of your own, put it next to `install.sh`
  and run it again; the installer warns about the ones left out.
- **Errors are MCP errors**, not a normal answer with an `error` key inside.
- With `git clone` and `pip install -e .`, run `pip install -e .` again after
  updating: the program needs `mcp` 2.3 (it was 1.x) and `paramiko` 5.1 (3.x).

The environment variables, the paths and the names of the tools and scripts are
the same. The four tools of 0.2.1 also work with a server that still has the
old scripts, and 0.2.1 works with the new ones.

### New

- Read-only tools: `vps_service_logs`, `vps_updates`, `vps_ssh_activity`,
  `vps_open_ports`, `vps_disk_usage`, `vps_docker` and `vps_timers`.
- `vps_status` starts with what needs attention, and adds failed units, every
  disk and its inodes, load, swap, the busiest processes, the days each
  certificate has left, whether fail2ban is running and how old the last backup
  is allowed to be.
- The prompt `server_review` goes through all the checks and sums them up.
- Docker containers are services too: `docker:web`.
- Several servers in the same configuration, with `VPS_SERVERS`.
- `VPS_CONFIRM=person` only accepts changes from clients that can ask the
  person, `VPS_READ_ONLY=true` leaves out everything that changes something, and
  `READ_ONLY_SERVICES` (`read-only` in `allowed_services.conf`) is for services
  that must never be restarted.
- `vpsdoctor-mcp check` tries the settings, the connection, the scripts, the key
  and the services, and says how to fix what is wrong. `vpsdoctor-mcp scripts`
  writes the folder for the server, so there is no need to clone the
  repository. `--env-file` reads the settings from a file.
- `install.sh --public-key-file` lets in a key created on your computer, so the
  private one never leaves it. The installer also warns when `AllowUsers` and
  the like in the configuration of sshd would keep the new user out.
- Before restarting nginx, Apache, PHP-FPM, HAProxy or sshd it tests their
  configuration, and leaves them running if it is wrong. If a service does not
  come back, the answer has its last log lines.
- Every change is written in the journal of the server
  (`journalctl -t vpsdoctor-mcp`).
- Answers have a schema (MCP structured output).

### Fixed

- `install.sh` stopped halfway on a clean server: it created the key in a folder
  its user could not write in.
- Running `install.sh` again overwrote `allowed_services.conf`. And if the
  private key had been deleted from the server, as the installer itself
  recommends, it created another one and the one in use stopped working.
- The scripts did not run on the server when they came from a clone on Windows,
  because of its line endings.
- `COMMAND_TIMEOUT` did not stop a script that took longer.
- Services with an `@` in the name, like `wg-quick@wg0`, were refused.
- `vps_status` ran `certbot` every time, which is slow. Now it reads the date in
  the certificates, which can also be from somebody else (`TLS_CERTS`).
- A backup whose marker file did not exist looked the same as not having set one.
- The scripts depended on the language of the server.
- An empty variable, such as `VPS_PORT=""`, ended in a Python error. Now empty
  means not set, except in the lists of services, where it means none, and all
  the wrong settings are listed at once.
- One line of `known_hosts` that paramiko does not understand, like that of a
  certificate authority, no longer breaks every tool.
- The README recommended trusting whatever key `ssh-keyscan` returned. `check`
  shows the fingerprint, to compare it with the one `install.sh` prints.

### Underneath

- The tests install everything on disposable servers (Debian 12 and 13, Ubuntu
  22.04, 24.04 and 26.04, AlmaLinux 9 and 10) and use it through an MCP client.
  CI also covers Python 3.10 to 3.14, Windows and macOS.
- The actions of CI are pinned to a commit and only have permission to read.
- Ready for PyPI and for the MCP registry, though not published there yet.

## [0.2.1] - 2026-09-15

- **Fix:** CI's `python` job was failing on a fresh install. `mcp` shipped a
  2.0 release that renamed `FastMCP` to `MCPServer` and changed other APIs;
  our dependency pin (`mcp[cli]>=1.20,<3`) allowed that 2.x line in, but the
  code still imports `from mcp.server.fastmcp import FastMCP` (the 1.x API).
  Pinned to `mcp[cli]>=1.20,<2` so installs consistently get a compatible
  1.x release, matching what the code actually uses.

## [0.2.0] - 2026-09-15

Renamed the project from `vertiguard-mcp` to `vpsdoctor-mcp` (package,
CLI command, default system user, default scripts dir, sudoers file —
everything). No functional changes. Breaking for anyone who'd already
started using the old name.

## [0.1.2] - 2026-09-15

Second review pass, requested explicitly to hunt for bugs and confirm no
credentials had leaked in anywhere.

- **Fix:** `install.sh` hardcoded the dedicated user's home as
  `/home/$SVC_USER`. `useradd`'s actual home-directory placement varies by
  distro; if it ever differed, `sshd` would look for `authorized_keys` in
  the real home while we wrote it to the wrong assumed path, breaking
  auth with no obvious cause. Now derived from `getent passwd`.
- **Fix:** `list_banned_ips.sh` extracted the banned-IP list with
  `awk -F:`, which shreds IPv6 addresses (they contain colons themselves).
  Any jail with an IPv6 ban would have returned a mangled, truncated list.
  Replaced with a label-anchored `sed` extraction.
- Installed and ran `shellcheck` for real (it wasn't available during the
  first pass) — fixed the two findings: an unquoted-word-splitting risk in
  `list_banned_ips.sh` (`read -a` instead of a bare `(...)` expansion) and
  documented one intentional redirect pattern in `install.sh`'s self-test
  with a `shellcheck disable` + explanation, so CI's shellcheck job won't
  flag it or go red on a false positive.
- Verified the IPv6 and IP-list parsing fixes against simulated
  `fail2ban-client` output, and restart/unban against simulated
  `systemctl`/`fail2ban-client`, not just syntax-checked.
- Scanned the full git history (every commit, not just the current tree)
  for credentials, private keys, and Miguel's real VPS IP/chat ID —
  clean. Nothing beyond `.env.example` placeholders was ever committed.

## [0.1.1] - 2026-09-15

Review pass before first publish — two of these were real bugs that would
have kept the server from working at all against a real VPS, not polish.

- **Fix:** `install.sh` created the dedicated user with a `nologin` shell,
  which makes OpenSSH refuse to run `exec_command` at all — every tool call
  would have failed. Now uses a real shell, with access instead restricted
  by `sudoers` and by `authorized_keys` options (no pty, no port/agent/X11
  forwarding).
- **Fix:** the SSH client only checked the system-wide `known_hosts`, not
  the user's own — against a VPS you'd already SSHed into normally, host
  key verification would still fail. Now checks both, and the README
  documents `ssh-keyscan` for a clean first connection.
- **Fix:** connection-level failures (unreachable host, auth failure,
  timeout, unknown host key) weren't caught anywhere and would surface as
  raw exceptions instead of a clean tool error; same for missing `.env`
  configuration on `vps_restart_service` / `vps_unban_ip`. All four tools
  now return a structured `{"error": ...}` in every failure case.
- Removed a module-level settings/connection cache in `server.py` that
  could go stale and disagreed with how `vps_restart_service` re-read
  settings independently — settings are now read fresh each call.
- Added: WARNING-level audit logging for every executed restart/unban.
- Added: `install.sh` now ends with a self-test (runs `snapshot.sh` via
  `sudo -n` as the dedicated user) so a broken sudoers rule or script is
  caught at install time, not on first real use.
- Added: `ruff` lint in CI.

## [0.1.0] - 2026-09-15

Initial release.

- `vps_status`, `vps_list_banned_ips`, `vps_restart_service`, `vps_unban_ip` MCP tools
- Vetted shell scripts + restricted sudoers user pattern (`scripts/install.sh`)
- Two-step confirmation for destructive actions
- Restart allowlist enforced independently on both the Python and shell side
