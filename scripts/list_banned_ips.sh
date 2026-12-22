#!/bin/bash -p
# The IP addresses banned right now in one fail2ban jail, or in all of them.
# Usage: list_banned_ips.sh [jail|all]   (jail defaults to sshd)
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

max=500 # addresses printed per jail; "total" always counts them all
jail="${1:-sshd}"
read_jail "$jail"

total=0 all_ips="" by_jail=""
for target in "${targets[@]}"; do
  read -ra ips < <(banned_ips "$target")
  total=$((total + ${#ips[@]}))
  list=""
  for ip in "${ips[@]:0:max}"; do list+="$(json_str "$ip"),"; done
  all_ips+="$list"
  by_jail+="$(json_str "$target"):[${list%,}],"
done
printf '{"ok":true,"jail":"%s","total":%d,"banned_ips":[%s],"by_jail":{%s}}\n' "$jail" "$total" "${all_ips%,}" "${by_jail%,}"
