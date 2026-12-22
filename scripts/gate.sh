#!/bin/bash -p
# The only thing the vpsdoctor-mcp SSH key can run. install.sh sets it as the forced command of the
# key (command="…" in authorized_keys), so sshd starts this, as the unprivileged user, whatever the
# client asked for. It accepts one kind of request:
#
#   sudo -n <folder>/<script>.sh [arguments]
#
# and runs that script from this folder. No shell, no file copies, no other command. sudo then
# applies its own list of scripts, and each script checks its own arguments.
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C

deny() {
  printf '{"ok":false,"error":"%s"}\n' "$1" >&2
  exit 126
}

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
request=${SSH_ORIGINAL_COMMAND:-}
[[ -n $request ]] || deny "this key only runs the vpsdoctor-mcp scripts, it does not open a shell"

# Plain words separated by single spaces. None of these characters means anything to a shell, and
# the request is never handed to one anyway.
pattern='^sudo -n (/[A-Za-z0-9_./-]*)?/([a-z0-9_]+\.sh)(( [A-Za-z0-9_.,:=@%+/-]+)*)$'
[[ $request =~ $pattern ]] || deny "this key only runs the vpsdoctor-mcp scripts"
script=${BASH_REMATCH[2]}
read -ra arguments <<<"${BASH_REMATCH[3]}"

[[ -f $here/$script && $script != gate.sh ]] || deny "$script is not installed on this server: run a newer install.sh"
exec sudo -n "$here/$script" ${arguments[@]+"${arguments[@]}"}
