# shellcheck shell=bash
# vpsdoctor-mcp · shared by the scripts in the parent folder: a safe environment, the two settings
# files and a few helpers to print JSON. Sourced, never run on its own.

# The scripts run as root: a fixed PATH and locale, whatever the caller had. The locale also keeps
# the commands' output in English, which is what the scripts parse.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/sbin:/usr/local/bin:/snap/bin LC_ALL=C
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICES_FILE="$HERE/allowed_services.conf"
CONFIG_FILE="$HERE/config.sh"

# A JSON string: quotes and backslashes escaped, newlines as \n, tabs as spaces and every other
# control character dropped (LC_ALL=C: bytes 0-31 and 127, never part of a UTF-8 character).
json_str() {
  local s=${1//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\t'/ }
  s=${s//[[:cntrl:]]/}
  printf '"%s"' "$s"
}

# Numbers read from a command are checked before they go into $(( )) or into the JSON as they are:
# bash would run a command hidden in a value like a[$(…)] while doing the arithmetic.
is_uint() { [[ ${1-} =~ ^[0-9]+$ ]]; }
is_num() { [[ ${1-} =~ ^[0-9]+(\.[0-9]+)?$ ]]; }
# $1 as a JSON number, or null. 10# keeps a leading zero from being read as octal.
uint_or_null() { if is_uint "${1-}"; then printf '%d' "$((10#$1))"; else printf null; fi; }

# Every failure ends here: one JSON object on stderr and exit status 1. The optional second
# argument is more JSON fields.
fail() {
  printf '{"ok":false,"error":%s%s}\n' "$(json_str "$1")" "${2:+,$2}" >&2
  exit 1
}

# Leaves a line in the system journal for every change made: journalctl -t vpsdoctor-mcp
audit() { logger -t vpsdoctor-mcp -- "$*" 2>/dev/null || true; }

# config.sh is optional, and it is sourced as root: it must be root's, and nobody else's to write.
if [[ -e $CONFIG_FILE ]]; then
  read -r conf_uid conf_mode < <(stat -c '%u %a' "$CONFIG_FILE")
  if [[ $conf_uid != 0 ]] || (((8#$conf_mode & 8#022) != 0)); then
    fail "$CONFIG_FILE must belong to root and not be writable by anyone else"
  fi
  # shellcheck source=/dev/null
  . "$CONFIG_FILE"
fi

# --- allowed_services.conf ------------------------------------------------------------------------

# A systemd service (nginx, php8.3-fpm, wg-quick@wg0) or a Docker container (docker:web).
valid_service() { [[ ${1-} =~ ^(docker:)?[A-Za-z0-9][A-Za-z0-9_.@-]*$ ]]; }

# The listed services, as "<service> full" or "<service> read-only" lines. Any word after the name
# counts as read-only, so a typo never allows a restart.
listed_services() {
  local name mode
  [[ -f $SERVICES_FILE ]] || return 0
  while read -r name mode || [[ -n $name ]]; do
    name=${name%$'\r'} mode=${mode%$'\r'}
    valid_service "$name" || continue
    if [[ -z $mode || $mode == \#* ]]; then mode=full; else mode=read-only; fi
    printf '%s %s\n' "$name" "$mode"
  done <"$SERVICES_FILE"
}

# full, read-only, or nothing when the service is not listed.
service_mode() {
  listed_services | awk -v name="$1" '$1 == name && mode != "read-only" {mode = $2} END {print mode}'
}

# What systemd or Docker says about a service: active, inactive, failed, running, exited…
service_state() {
  local state
  if [[ $1 == docker:* ]]; then
    # In a variable, because docker prints an empty line before it fails.
    state=$(docker inspect -f '{{.State.Status}}' -- "${1#docker:}" 2>/dev/null) || state="not found"
    printf '%s\n' "$state"
    return
  fi
  state=$(systemctl is-active -- "$1" 2>/dev/null)
  if [[ $state != active && $(systemctl show -p LoadState --value -- "$1" 2>/dev/null) == not-found ]]; then
    state="not found"
  fi
  printf '%s\n' "${state:-unknown}"
}

# --- fail2ban -------------------------------------------------------------------------------------

# Reads the jail a script was asked for ("all" is every one of them) into the array $targets.
targets=()
read_jail() {
  [[ ${1-} =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || fail "invalid jail name"
  command -v fail2ban-client >/dev/null || fail "fail2ban is not installed on this server"
  fail2ban-client ping >/dev/null 2>&1 || fail "fail2ban is installed but it is not running"
  read -ra targets < <(jails)
  [[ $1 == all ]] && return
  [[ " ${targets[*]} " == *" $1 "* ]] || fail "fail2ban has no jail called $1. It has: ${targets[*]:-none}"
  targets=("$1")
}
jails() { fail2ban-client status 2>/dev/null | sed -n 's/^.*Jail list:[[:space:]]*//p' | tr ',' ' '; }
# Everything after the label, not the fields between colons: an IPv6 address has colons too.
banned_ips() { fail2ban-client status "$1" 2>/dev/null | sed -n 's/^.*[Bb]anned IP list:[[:space:]]*//p'; }

# --- logs and disks -------------------------------------------------------------------------------

# Log text from stdin into $json_lines, a JSON list of lines. Each line is cut at 500 characters and
# the oldest ones are dropped past 16 KB, so one answer can't flood the model; $truncated says so.
# shellcheck disable=SC2034 # used by the scripts that call read_lines
json_lines="[]" truncated=false
# shellcheck disable=SC2034
read_lines() {
  local -a all
  local i line size=0 out=""
  mapfile -t all
  for ((i = ${#all[@]} - 1; i >= 0; i--)); do
    line=${all[i]:0:500}
    size=$((size + ${#line} + 3))
    if ((size > 16384)); then
      truncated=true
      break
    fi
    out="$(json_str "$line"),$out"
  done
  json_lines="[${out%,}]"
}

# Local disks, one per line: "<size KB> <used KB> <available KB> <used%> <inodes used%> <mount point>".
# The root is asked for on its own because in a container it is an overlay, which the second list
# leaves out.
local_disks() {
  {
    timeout 10 df -k --output=size,used,avail,pcent,ipcent,target /
    timeout 10 df -k -l --output=size,used,avail,pcent,ipcent,target \
      -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs
  } 2>/dev/null | awk '$1 ~ /^[0-9]+$/ && !seen[$0]++'
}
