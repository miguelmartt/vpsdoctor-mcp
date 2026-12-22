#!/bin/bash -p
# Ports this server listens on, the program behind each one, and what firewalld or ufw let through.
# No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

ports=""
while read -r protocol address port process; do
  is_uint "$port" || continue
  loopback=false
  case $address in 127.* | ::1 | ::ffff:127.*) loopback=true ;; esac
  ports+="{\"protocol\":$(json_str "$protocol"),\"port\":$port,\"address\":$(json_str "$address"),\"loopback_only\":$loopback,\"process\":$(json_str "$process")},"
done < <(ss -H -tulnp 2>/dev/null | awk '
  {
    port = $5; sub(/^.*:/, "", port)
    address = $5; sub(/:[^:]*$/, "", address); gsub(/[][]|%[^:]*$/, "", address)
    process = ""
    if (match($0, /users:\(\("[^"]*"/)) process = substr($0, RSTART + 9, RLENGTH - 10)
    line = $1 " " address " " port " " process
    if (!seen[line]++) print line
  }' | sort -k3,3n -k1,1 | head -200)

# Docker publishes its ports before these rules, so a published port is open even if not listed.
firewall=null allows=""
if systemctl is-active firewalld >/dev/null 2>&1; then
  firewall='"firewalld"'
  allows=$(firewall-cmd --list-services 2>/dev/null; firewall-cmd --list-ports 2>/dev/null; firewall-cmd --list-rich-rules 2>/dev/null)
  allows=$(sed -E '/^rule /!s/ /\n/g' <<<"$allows")
elif command -v ufw >/dev/null && [[ $(ufw status 2>/dev/null) == *"Status: active"* ]]; then
  firewall='"ufw"'
  allows=$(ufw status 2>/dev/null | awk '/ALLOW|LIMIT/ {gsub(/  +/, " "); print}')
fi
rules=""
while read -r rule; do
  [[ -n $rule ]] && rules+="$(json_str "$rule"),"
done < <(head -40 <<<"$allows")
printf '{"ports":[%s],"firewall":%s,"firewall_allows":[%s]}\n' "${ports%,}" "$firewall" "${rules%,}"
