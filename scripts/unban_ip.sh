#!/bin/bash -p
# Unbans an IP address in one fail2ban jail, or in all of them.
# Usage: unban_ip.sh <ip> [jail|all]   (jail defaults to sshd)
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

ip="${1:-}" jail="${2:-sshd}"
[[ -n $ip ]] || fail "missing ip argument"
# The Python server has already parsed it as an address; this is the check on this side.
[[ $ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ || $ip =~ ^[0-9a-fA-F]*:[0-9a-fA-F:]*:[0-9a-fA-F:.]*$ ]] || fail "invalid ip address"
read_jail "$jail"

unbanned=""
for target in "${targets[@]}"; do
  # unbanip succeeds even when the address was not banned, so look first and say so.
  [[ " $(banned_ips "$target") " == *" $ip "* ]] || continue
  output=$(fail2ban-client set "$target" unbanip "$ip" 2>&1) || fail "fail2ban could not unban $ip in $target. $output"
  unbanned+="$(json_str "$target"),"
  audit "unban $ip in $target"
done
printf '{"ok":true,"action":"unban","ip":"%s","jail":"%s","was_banned":%s,"unbanned_in":[%s]}\n' \
  "$ip" "$jail" "$([[ -n $unbanned ]] && echo true || echo false)" "${unbanned%,}"
