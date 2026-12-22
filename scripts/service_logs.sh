#!/bin/bash -p
# The last log lines of one of the services in allowed_services.conf: its journal (or its container's
# output) and the error log files it is known to write.
# Usage: service_logs.sh <service> [lines, 1-200]   (50 by default)
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

service="${1:-}" lines="${2:-50}"
[[ -n $service ]] || fail "missing service argument"
valid_service "$service" || fail "invalid service name"
if [[ ! $lines =~ ^[1-9][0-9]{0,2}$ ]] || ((lines > 200)); then fail "lines must be a number from 1 to 200"; fi
[[ -n $(service_mode "$service") ]] || fail "$service is not in allowed_services.conf"
state=$(service_state "$service")
[[ $state != "not found" ]] || fail "this server has no service called $service"

# Many services log their errors to a file, not to the journal. SERVICE_LOG_FILES (config.sh) adds
# more, as a list of "service=/path/to/file".
log_files() {
  local entry
  case ${service%.service} in
    nginx) printf '%s\n' /var/log/nginx/error.log ;;
    apache2) printf '%s\n' /var/log/apache2/error.log ;;
    httpd) printf '%s\n' /var/log/httpd/error_log ;;
    mysql | mysqld | mariadb) printf '%s\n' /var/log/mysql/error.log /var/log/mysqld.log /var/log/mariadb/mariadb.log ;;
    php*-fpm) # php8.3-fpm in Debian, php-fpm in RHEL and php83-php-fpm in the Remi repository
      local name=${service%.service}
      printf '%s\n' "/var/log/$name.log" /var/log/php-fpm/error.log "/var/opt/remi/${name%-php-fpm}/log/php-fpm/error.log"
      ;;
  esac
  # shellcheck disable=SC2086 # a list of words
  for entry in ${SERVICE_LOG_FILES:-}; do
    [[ $entry == "$service="/* ]] && printf '%s\n' "${entry#*=}"
  done
}

sources=""
# Adds the last lines read from stdin as one more source, unless there are none.
add_source() {
  read_lines
  [[ $json_lines == "[]" ]] || sources+="{\"source\":$(json_str "$1"),\"lines\":$json_lines},"
}

if [[ $service == docker:* ]]; then
  add_source "container output" < <(docker logs --tail "$lines" --timestamps -- "${service#docker:}" 2>&1)
else
  add_source journal < <(journalctl -u "$service" -n "$lines" --no-pager --no-hostname -o short-iso -q 2>/dev/null)
fi

# The service's own user can usually write in the folder of its logs, so a log could be swapped for a
# link to a file only root can read. The file is opened first, and read only if it is not a link.
while read -r file; do
  [[ -f $file ]] || continue
  real="$(realpath "$(dirname "$file")")/$(basename "$file")"
  exec 9<"$file"
  [[ $(readlink /proc/self/fd/9) == "$real" ]] && add_source "$file" < <(tail -n "$lines" <&9)
  exec 9<&-
done < <(log_files | sort -u)

printf '{"service":%s,"state":%s,"sources":[%s],"truncated":%s}\n' \
  "$(json_str "$service")" "$(json_str "$state")" "${sources%,}" "$truncated"
