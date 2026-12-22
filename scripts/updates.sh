#!/bin/bash -p
# Pending system updates: how many, which ones are security fixes, whether they install on their own
# and whether a reboot is due. Installs nothing. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

max=50 # package names printed; the counts are always complete
list_age=null automatic=false reboot=null

if command -v dnf >/dev/null; then
  manager=dnf
  names() { awk '/^Obsoleting/ {exit} /^[A-Za-z0-9][^ ]*\.[a-z0-9_]+( |$)/ {sub(/\.[^.]*$/, "", $1); print $1}' | sort -u; }
  # 100 means there are updates, 0 that there are none. dnf refreshes its own lists when they expire.
  output=$(timeout 30 dnf -q check-update 2>&1)
  case $? in
    0 | 100) ;;
    124) fail "dnf did not answer in 30 seconds. It may be downloading its package lists: try again in a minute" ;;
    *) fail "dnf could not check for updates. $(tail -n 3 <<<"$output")" ;;
  esac
  pending=$(names <<<"$output")
  security=$(timeout 10 dnf -q -C check-update --security 2>/dev/null | names)
  # dnf-automatic.timer does what automatic.conf says; the -install one always installs.
  if systemctl is-enabled dnf-automatic-install.timer >/dev/null 2>&1; then
    automatic=true
  elif systemctl is-enabled dnf-automatic.timer >/dev/null 2>&1 || systemctl is-enabled dnf5-automatic.timer >/dev/null 2>&1; then
    grep -qsE '^\s*apply_updates\s*=\s*(yes|true|1)' /etc/dnf/automatic.conf /etc/dnf/dnf5-plugins/automatic.conf && automatic=true
  fi
  # Exit status 1 is "reboot"; the plugin may not be there, and then --help fails.
  if timeout 10 dnf -q -C needs-restarting --help >/dev/null 2>&1; then
    if timeout 10 dnf -q -C needs-restarting -r >/dev/null 2>&1; then reboot=false; else reboot=true; fi
  fi
elif command -v apt-get >/dev/null; then
  manager=apt
  compgen -G "/var/lib/apt/lists/*Packages*" >/dev/null || fail "apt has no package lists: run apt update on the server"
  # A simulation: it prints "Inst name [old] (new origin:version/suite [arch])" and touches nothing.
  output=$(timeout 30 apt-get -s -o Debug::NoLocking=1 dist-upgrade 2>&1) ||
    fail "apt could not check for updates. $(tail -n 3 <<<"$output")"
  pending=$(awk '$1 == "Inst" && $3 ~ /^\[/ {print $2}' <<<"$output" | sort -u)
  security=$(awk '$1 == "Inst" && $3 ~ /^\[/ && tolower($0) ~ /-security/ {print $2}' <<<"$output" | sort -u)
  # apt only knows what the last "apt update" brought, so say how long ago that was.
  newest=$(stat -c %Y /var/lib/apt/lists /var/lib/apt/lists/partial /var/lib/apt/periodic/update-success-stamp 2>/dev/null | sort -n | tail -1)
  is_uint "$newest" && list_age=$((($(date +%s) - newest) / 3600))
  if command -v unattended-upgrade >/dev/null && systemctl is-enabled apt-daily-upgrade.timer >/dev/null 2>&1 &&
    apt-config dump APT::Periodic::Unattended-Upgrade 2>/dev/null | grep -q '"[1-9]'; then
    automatic=true
  fi
else
  fail "no dnf or apt on this server"
fi

# The file is how Debian and Ubuntu ask for a reboot. Without it, a newer kernel than the one running
# is still a reason, and with no kernel in /boot (a container) there is no way to tell.
if [[ -e /run/reboot-required ]]; then
  reboot=true
elif [[ $reboot == null ]]; then
  newest=$(find /boot -maxdepth 1 -name 'vmlinuz-*' ! -name '*rescue*' -printf '%f\n' 2>/dev/null | sort -V | tail -1)
  if [[ -n $newest ]]; then
    if [[ $newest == "vmlinuz-$(uname -r)" ]]; then reboot=false; else reboot=true; fi
  fi
fi

json_list() { while read -r name; do [[ -n $name ]] && printf '%s,' "$(json_str "$name")"; done < <(head -n "$max" <<<"$1"); }
pending_list=$(json_list "$pending") security_list=$(json_list "$security")
printf '{"manager":"%s","pending":%d,"security":%d,"packages":[%s],"security_packages":[%s],"lists_age_hours":%s,"automatic":%s,"reboot_required":%s}\n' \
  "$manager" "$(grep -c . <<<"$pending")" "$(grep -c . <<<"$security")" "${pending_list%,}" "${security_list%,}" "$list_age" "$automatic" "$reboot"
