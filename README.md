# vpsdoctor-mcp

[Leer en español](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/README.es.md)

<!-- mcp-name: io.github.miguelmartt/vpsdoctor-mcp -->

An [MCP](https://modelcontextprotocol.io) server to look after a Linux VPS from Claude Code, Claude Desktop, Cursor or any other MCP client. It works over plain SSH and leaves nothing running on the server.

Ask "how is the server?" and you get first what needs attention: a stopped service, a disk filling up, a certificate about to expire, a backup that did not run. Ask why, and it reads the logs. Ask it to restart nginx, and it asks you to confirm it first.

## How it stays safe

An AI client with a shell on your server can do anything, including what a stranger writes in a log for it to read. This one never gets a shell:

- **A closed set of scripts.** On the server it can only run the bash scripts in [`scripts/`](https://github.com/miguelmartt/vpsdoctor-mcp/tree/main/scripts). You install them yourself, and none of them takes a command as an argument.
- **A key that opens nothing else.** Its SSH key is tied to a small program that only lets those scripts through: no shell, no file copies, no tunnels.
- **A user without privileges.** It can run those scripts as root thanks to a `sudo` rule that lists them one by one, and nothing else.
- **Every change takes a confirmation.** There are only two: restarting a service and unbanning an IP address. If your client can show you a question, only you can answer it; if it can't, it takes two calls, and the model has to ask you in between. [How it works](#confirming-a-change).
- **A list of services on each side.** To read the logs of a service or restart it, it has to be in both: the one on your computer and the one on the server.

## What it does

| Tool | What you get |
|---|---|
| `vps_status` | What needs attention and the data behind it: services, failed units, disks, memory, load, busiest processes, TLS certificates, fail2ban and the last backup |
| `vps_service_logs` | The last lines of a service or container, from the journal and its error log files |
| `vps_updates` | Pending updates, which ones are security fixes, whether they install on their own and whether the server needs a reboot |
| `vps_ssh_activity` | Who logged in over SSH in the last 24 hours, the failed attempts and the settings of sshd that matter most |
| `vps_open_ports` | The ports the server listens on, the program behind each one and what the firewall lets through |
| `vps_disk_usage` | The biggest folders and files |
| `vps_docker` | The containers: state, health, restarts, ports, CPU and memory |
| `vps_timers` | The systemd timers: when they ran, when they run next and how they ended |
| `vps_list_banned_ips` | The IP addresses banned by fail2ban |
| `vps_restart_service` | Restarts a service or container, once you confirm it. It tests the configuration of nginx, Apache, PHP-FPM, HAProxy and sshd first |
| `vps_unban_ip` | Unbans an IP address, once you confirm it |

There is also a prompt, `server_review`, that goes through all the checks and sums up what to do. In Claude Code it is `/mcp__vpsdoctor__server_review`.

## Setting it up

The server needs systemd and sudo. The tests install it on Debian 12 and 13, Ubuntu 22.04, 24.04 and 26.04, and AlmaLinux 9 and 10. Your computer can be Linux, macOS or Windows; the commands below also work in PowerShell.

### 1. On your computer

Install the program with [uv](https://docs.astral.sh/uv/getting-started/installation/) (or with pipx: `pipx install` and the same address), create a key only for this and copy the scripts to the server:

```bash
uv tool install git+https://github.com/miguelmartt/vpsdoctor-mcp@v0.3.0
ssh-keygen -t ed25519 -f "$HOME/.ssh/vpsdoctor-mcp"
vpsdoctor-mcp scripts
cp "$HOME/.ssh/vpsdoctor-mcp.pub" vpsdoctor-scripts-0.3.0/key.pub
scp -r vpsdoctor-scripts-0.3.0 you@your-vps:
```

When `ssh-keygen` asks for a passphrase, press Enter: the program uses the key on its own, with nobody there to type it.

### 2. On the server

Read `install.sh`, run it as root and write down which services you want to look after:

```bash
sudo bash vpsdoctor-scripts-0.3.0/install.sh --public-key-file vpsdoctor-scripts-0.3.0/key.pub
sudo nano /opt/vpsdoctor-mcp/allowed_services.conf
```

`install.sh` creates the user `vpsdoctor-mcp`, puts the scripts in `/opt/vpsdoctor-mcp`, writes the `sudo` rule, lets your key in and checks that it all works. After that you can delete `vpsdoctor-scripts-0.3.0`, there and on your computer. In `allowed_services.conf` goes one service per line: `nginx`, `docker:web` for a container, or `postgresql read-only` for one that must never be restarted.

If you want it to watch your last backup, certificates that are not from Let's Encrypt or the log files of your own programs, copy `config.sh.example` to `config.sh` in that folder and fill it in.

### 3. Your settings

Save them in a file, for example `vps.env`:

```bash
VPS_HOST=your-vps
VPS_USER=vpsdoctor-mcp
VPS_SSH_KEY_PATH=~/.ssh/vpsdoctor-mcp
ALLOWED_SERVICES=nginx,mariadb
```

And try them:

```bash
vpsdoctor-mcp --env-file vps.env check
```

If your computer doesn't know the server yet, it shows you its fingerprint, to compare it with the one `install.sh` printed. Then it checks the connection, the scripts, the key and the services, and says how to fix what is wrong.

### 4. Your AI client

In Claude Code:

```bash
claude mcp add --scope user vpsdoctor '--' vpsdoctor-mcp --env-file /full/path/to/vps.env
```

The quotes are for PowerShell, which can drop a bare `--`.

In Claude Desktop, Cursor and other clients with a JSON file:

```json
{
  "mcpServers": {
    "vpsdoctor": {
      "command": "vpsdoctor-mcp",
      "args": ["--env-file", "/full/path/to/vps.env"]
    }
  }
}
```

If the client says it can't find `vpsdoctor-mcp`, write its full path: it is in the folder that `uv tool dir --bin` prints. The settings can also go in `env`, without a file, as in [this example](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/examples/claude_desktop_config.json).

## Confirming a change

- **If your client can ask you** (MCP calls it elicitation, and Claude Code has it), the question appears on your screen, with the service and the server. The model can't answer it for you, and there is no code to skip it.
- **If it can't**, the first call changes nothing. It returns a code that works once, for five minutes and only for that same change, and the model has to ask you before it calls again with the code. That makes sure there are two steps, but nobody can check that the model really asked you.

To accept changes only from clients that can ask you, set `VPS_CONFIRM=person`. To rule out changes altogether, set `VPS_READ_ONLY=true`: the two tools that make them disappear.

## Settings

| Variable | By default | What it is |
|---|---|---|
| `VPS_HOST` | required | The address of the server: a name or an IP, not an alias of `~/.ssh/config` |
| `VPS_USER` | required | `vpsdoctor-mcp`, the user that `install.sh` creates |
| `VPS_SSH_KEY_PATH` | required | Its private key, on your computer |
| `ALLOWED_SERVICES` | `nginx` | The services it can look at and restart, separated by commas |
| `READ_ONLY_SERVICES` | none | The ones it can look at but never restart |
| `VPS_READ_ONLY` | `false` | `true` leaves out everything that changes the server |
| `VPS_CONFIRM` | `auto` | `person` only accepts changes from clients that can ask you |
| `VPS_PORT` | `22` | The SSH port |
| `VPS_KNOWN_HOSTS` | `~/.ssh/known_hosts` | Where the keys of the servers you know are |
| `SCRIPTS_DIR` | `/opt/vpsdoctor-mcp` | The folder of the scripts on the server |
| `SSH_CONNECT_TIMEOUT` | `10` | Seconds to wait for the connection |
| `COMMAND_TIMEOUT` | `20` | Seconds to wait for a script. The slow ones have more |
| `VPS_SERVERS` | none | The names of your servers, if there are several |

An empty variable counts as not set, except in the two lists of services, where it means none. If a variable is both in the file and in the environment, the environment wins.

### Several servers

Give each one a name, and end with it the variables that are only for that server. The rest are for all of them, except `VPS_HOST`, which each server must have:

```bash
VPS_SERVERS=web,db
VPS_HOST_WEB=web.example.com
VPS_HOST_DB=db.example.com
VPS_USER=vpsdoctor-mcp
VPS_SSH_KEY_PATH=~/.ssh/vpsdoctor-mcp
ALLOWED_SERVICES=nginx
ALLOWED_SERVICES_DB=postgresql
VPS_READ_ONLY_DB=true
```

## Good to know

- **What it reads goes to your AI provider.** The logs of your services may contain addresses, names or anything else your programs write in them.
- **A log can try to fool the model**, because part of what it says was written by whoever visits your server. The tools warn the model, but what really protects you is that it can do little: two kinds of changes, within your lists, and you confirm them.
- **The confirmation happens on your computer.** Whoever steals the private key can't open a shell, but can run these scripts, restarts included. On the server, mark as `read-only` whatever must never be restarted.
- **It doesn't talk to servers it doesn't know.** If the key of the server is not in `known_hosts`, or has changed, there is no connection.
- **Every change is written down**, in the log your client keeps of its MCP servers and on the server itself: `journalctl -t vpsdoctor-mcp`.
- **There is no telemetry.** The only connection it makes is the SSH one.

## Updating

Update the program, and then the scripts on the server:

```bash
uv tool install --force git+https://github.com/miguelmartt/vpsdoctor-mcp@v0.3.0
vpsdoctor-mcp scripts
scp -r vpsdoctor-scripts-0.3.0 you@your-vps:
ssh -t you@your-vps "sudo bash vpsdoctor-scripts-0.3.0/install.sh"
```

`install.sh` keeps your key, your services and your `config.sh`. `vpsdoctor-mcp check` tells you whether both sides are on the same version. Coming from 0.2.1, read [what changes](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/CHANGELOG.md) first.

## Uninstalling

On the server:

```bash
sudo rm /etc/sudoers.d/vpsdoctor-mcp
sudo rm -r /opt/vpsdoctor-mcp
sudo userdel vpsdoctor-mcp
sudo rm -r /home/vpsdoctor-mcp
```

On your computer, `uv tool uninstall vpsdoctor-mcp`.

## Contributing

Ideas, problems and changes are welcome. [CONTRIBUTING.md](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/CONTRIBUTING.md) explains how to add a tool and how to run the tests, which install everything on disposable servers with Docker.

## Part of the VerticeDev open-source line

Sibling project: [`vertice-automations`](https://github.com/miguelmartt/vertice-automations), self-hosted automations as small Python services. One of them, VertiGuard, sends alerts and has a Telegram bot for the same kind of server.

## License

MIT. See [LICENSE](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/LICENSE).
