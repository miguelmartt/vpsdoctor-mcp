#!/bin/bash -p
# Restarts one service or container, if allowed_services.conf lists it without "read-only".
# Usage: restart_service.sh <service>
#
# Second line of defence: the Python server has already checked ALLOWED_SERVICES, and this checks
# its own list. It also runs the service's own configuration test first, where there is one: a typo
# in a config file must not take down something that is still running.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

service="${1:-}"
[[ -n $service ]] || fail "missing service argument"
valid_service "$service" || fail "invalid service name"
case "$(service_mode "$service")" in
  full) ;;
  read-only) fail "$service is read-only in allowed_services.conf" ;;
  *) fail "$service is not in allowed_services.conf" ;;
esac
[[ $(service_state "$service") != "not found" ]] || fail "this server has no service called $service"

# Checks the configuration a service would start with. Succeeds when there is nothing to check.
config_test() {
  local command program output
  local -a arguments
  # The program is the one its unit starts: php-fpm has a different name in every distribution.
  command=$(systemctl show -p ExecStart --value -- "$1" 2>/dev/null | head -1)
  program=$(sed -n 's/^{ path=\([^ ;]*\).*/\1/p' <<<"$command")
  case ${1%.service} in
    nginx | apache2 | httpd | ssh | sshd | php*-fpm) arguments=(-t) ;;
    haproxy)
      arguments=(-c -f /etc/haproxy/haproxy.cfg)
      # AlmaLinux and the like also load this folder, and one file can need the other.
      [[ $command == *CFGDIR* ]] && arguments+=(-f /etc/haproxy/conf.d)
      ;;
    *) return 0 ;;
  esac
  [[ -x $program ]] || return 0
  output=$(timeout 20 "$program" "${arguments[@]}" 2>&1) && return 0
  # Not a fault in the configuration: sshd misses its folder in /run while it is stopped.
  [[ $output == *"privilege separation directory"* ]] && return 0
  printf '%s' "$output"
  return 1
}

if [[ $service == docker:* ]]; then
  output=$(docker restart -- "${service#docker:}" 2>&1)
  status=$?
else
  if ! output=$(config_test "$service"); then
    audit "restart of $service refused: its configuration test failed"
    fail "not restarted: the configuration test of $service failed. $service keeps running as it was. $output"
  fi
  output=$(systemctl restart -- "$service" 2>&1)
  status=$?
fi

# Some services start and die a moment later.
sleep 2
state=$(service_state "$service")
audit "restart $service: ${state:-unknown}"
if ((status == 0)) && [[ $state == active || $state == running ]]; then
  printf '{"ok":true,"action":"restart","service":%s,"state":%s}\n' "$(json_str "$service")" "$(json_str "$state")"
  exit 0
fi

if [[ $service == docker:* ]]; then
  read_lines < <(docker logs --tail 15 -- "${service#docker:}" 2>&1)
else
  # The last lines are the ones that say why, and a busy server may not have written them yet.
  timeout 5 journalctl --sync 2>/dev/null
  read_lines < <(journalctl -u "$service" -n 15 --no-pager --no-hostname -o short-iso -q 2>/dev/null)
fi
fail "$service is $state after the restart. $output" \
  "\"action\":\"restart\",\"service\":$(json_str "$service"),\"state\":$(json_str "$state"),\"log\":$json_lines"
