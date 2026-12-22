#!/bin/bash -p
# systemd timers: when each one ran last, when it runs next and how the unit it starts ended. The
# times are microseconds since 1970, as systemd gives them. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

timers=$(systemctl list-timers --all --no-pager --output=json 2>/dev/null)
[[ $timers == \[* ]] || fail "this systemd can't list its timers as JSON (it takes version 248 or later)"

mapfile -t names < <(systemctl list-units --all --type=timer --no-legend --plain --no-pager 2>/dev/null | awk '{print $1}')
mapfile -t units < <(systemctl show -p Unit --value -- "${names[@]}" 2>/dev/null | grep .)
results=""
if ((${#units[@]})); then
  while read -r unit result status; do
    results+="$(json_str "$unit"):{\"result\":$(json_str "$result"),\"exit_status\":$(uint_or_null "$status")},"
  done < <(systemctl show -p Id -p Result -p ExecMainStatus -- "${units[@]}" 2>/dev/null | awk -F= '
    function flush() { if (id != "" && result != "") print id, result, status; id = result = status = "" }
    $1 == "Id" {id = $2} $1 == "Result" {result = $2} $1 == "ExecMainStatus" {status = $2} /^$/ {flush()} END {flush()}')
fi
printf '{"timers":%s,"results":{%s}}\n' "$timers" "${results%,}"
