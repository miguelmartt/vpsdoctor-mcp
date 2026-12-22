#!/bin/bash -p
# The state of the server right now: services, disks, memory, CPU and the processes using most of
# them, failed units, certificates, fail2ban and the age of the last backup. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

now=$(date +%s)

# --- services in allowed_services.conf ---
services="" read_only=""
while read -r name mode; do
  services+="$(json_str "$name"):$(json_str "$(service_state "$name")"),"
  [[ $mode == read-only ]] && read_only+="$(json_str "$name"),"
done < <(listed_services)

failed_units=""
while read -r unit _; do
  failed_units+="$(json_str "$unit"),"
done < <(systemctl list-units --state=failed --no-legend --plain --no-pager 2>/dev/null | head -20)

# --- CPU and processes ---
# Two samples of /proc one second apart, compared: "cpu <used %>", and then "<pid> <CPU %> <memory in
# pages> <name>" per process. 100 % is one whole core for a process, and all of them for the total.
sample() { cat /proc/stat /proc/[0-9]*/stat 2>/dev/null; }
cores=$(nproc 2>/dev/null)
is_uint "$cores" || cores=1
usage=$(
  { sample; echo "second sample"; sleep 1; sample; } | awk -v cores="$cores" '
    $0 == "second sample" { second = 1; next }
    $1 == "cpu" {
      total = -before_total; idle = -before_idle
      for (i = 2; i <= 9; i++) total += $i
      idle += $5 + $6
      if (second) printf "cpu %d\n", (total > 0) ? 100 * (total - idle) / total : 0
      before_total = total; before_idle = idle
      next
    }
    /^[0-9]+ \(/ {
      # The name goes between the first "(" and the last ")", and may have both of them in it.
      rest = $0; sub(/^.*\) /, "", rest); split(rest, field, " ")
      time = field[12] + field[13]
      if (!second) { before[$1] = time; next }
      if (!($1 in before) || total <= 0) next
      name = substr($0, length($1) + 3, length($0) - length(rest) - length($1) - 4)
      printf "%d %d %d %s\n", $1, 100 * cores * (time - before[$1]) / total, field[22], name
    }'
)
cpu_used=$(sed -n 's/^cpu //p' <<<"$usage")
page_kb=$(($(getconf PAGESIZE) / 1024))
top=""
while read -r pid cpu pages name; do
  if ! is_uint "$pid" || ! is_uint "$cpu" || ! is_uint "$pages"; then continue; fi
  top+="{\"pid\":$pid,\"name\":$(json_str "$name"),\"cpu_pct\":$cpu,\"memory_mb\":$((pages * page_kb / 1024))},"
done < <(
  processes=$(grep -v '^cpu ' <<<"$usage")
  { sort -k3,3nr <<<"$processes" | head -5; sort -k2,2nr <<<"$processes" | head -5 | awk '$2 >= 5'; } | awk '!seen[$1]++'
)

# --- memory, load and time running ---
read -r mem_total mem_available swap_total swap_free < <(awk '
  /^MemTotal:/ {t = $2} /^MemAvailable:/ {a = $2} /^SwapTotal:/ {st = $2} /^SwapFree:/ {sf = $2}
  END {printf "%d %d %d %d\n", t / 1024, a / 1024, st / 1024, sf / 1024}' /proc/meminfo)
read -r load1 load5 load15 _ </proc/loadavg
if ! is_num "$load1" || ! is_num "$load5" || ! is_num "$load15"; then load1=0 load5=0 load15=0; fi
uptime_s=$(cut -d. -f1 /proc/uptime)
is_uint "$uptime_s" || uptime_s=0
uptime="up $((uptime_s / 86400)) days, $((uptime_s % 86400 / 3600)) hours, $((uptime_s % 3600 / 60)) minutes"

# --- disks ---
disks="" root_pct=null
while read -r size used available pct inodes mount; do
  if ! is_uint "$size" || ! is_uint "$used" || ! is_uint "$available" || [[ ! -d $mount ]]; then continue; fi
  pct=$(uint_or_null "${pct%\%}")
  [[ $mount == / ]] && root_pct=$pct
  disks+="{\"mount\":$(json_str "$mount"),\"size_mb\":$((size / 1024)),\"used_mb\":$((used / 1024)),"
  disks+="\"available_mb\":$((available / 1024)),\"used_pct\":$pct,\"inodes_used_pct\":$(uint_or_null "${inodes%\%}")},"
done < <(local_disks)

# --- TLS certificates: the date in the file itself, no certbot needed ---
certificates=""
# shellcheck disable=SC2086 # TLS_CERTS is a list of paths, and they can have wildcards
for cert in ${TLS_CERTS:-/etc/letsencrypt/live/*/cert.pem}; do
  [[ -f $cert ]] || continue
  name=$cert
  [[ $cert == */live/*/cert.pem ]] && name=$(basename "$(dirname "$cert")")
  end=$(openssl x509 -enddate -noout -in "$cert" 2>/dev/null | cut -d= -f2)
  end=$([[ -n $end ]] && date -u -d "$end" +%s 2>/dev/null)
  if is_uint "$end"; then
    # Rounded down, so that 0 is the last day and one that expired an hour ago has -1 left.
    left=$((end - now)) && ((left < 0)) && left=$((left - 86399))
    certificates+="{\"name\":$(json_str "$name"),\"expiry\":\"$(date -u -d "@$end" +%Y-%m-%dT%H:%M:%SZ)\",\"days_left\":$((left / 86400))},"
  else
    certificates+="{\"name\":$(json_str "$name"),\"expiry\":null,\"days_left\":null},"
  fi
done

# --- fail2ban ---
fail2ban="not installed" banned=""
if command -v fail2ban-client >/dev/null; then
  fail2ban=stopped
  fail2ban-client ping >/dev/null 2>&1 && fail2ban=running
  for jail in $(jails); do
    banned+="$(json_str "$jail"):$(banned_ips "$jail" | wc -w),"
  done
fi

# --- last backup, if config.sh says where to look ---
backup=null
if [[ -n ${BACKUP_MARKER_PATH:-} ]]; then
  exists=false age=null max_age=${BACKUP_MAX_AGE_HOURS:-48}
  is_uint "$max_age" || max_age=48
  modified=$(stat -c %Y -- "$BACKUP_MARKER_PATH" 2>/dev/null)
  is_uint "$modified" && exists=true age=$(((now - modified) / 3600))
  backup="{\"marker\":$(json_str "$BACKUP_MARKER_PATH"),\"exists\":$exists,\"age_hours\":$age,\"max_age_hours\":$((10#$max_age))}"
fi

os=$(sed -n 's/^PRETTY_NAME="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' /etc/os-release 2>/dev/null)
cat <<JSON
{
  "scripts_version": $(json_str "$(cat "$HERE/VERSION" 2>/dev/null)"),
  "time": "$(date +%Y-%m-%dT%H:%M:%S%:z)",
  "hostname": $(json_str "$(uname -n)"),
  "os": $(json_str "$os"),
  "kernel": $(json_str "$(uname -r)"),
  "uptime": "$uptime",
  "uptime_s": $uptime_s,
  "services": {${services%,}},
  "services_read_only": [${read_only%,}],
  "failed_units": [${failed_units%,}],
  "cpu_count": $cores,
  "cpu_used_pct": $(uint_or_null "$cpu_used"),
  "load": [$load1, $load5, $load15],
  "ram_used_mb_of_total": "$((mem_total - mem_available))/$mem_total",
  "memory": {"total_mb": $mem_total, "available_mb": $mem_available, "swap_total_mb": $swap_total, "swap_used_mb": $((swap_total - swap_free))},
  "top_processes": [${top%,}],
  "disk_used_pct": $root_pct,
  "disks": [${disks%,}],
  "tls_certificates": [${certificates%,}],
  "fail2ban": "$fail2ban",
  "fail2ban_banned_by_jail": {${banned%,}},
  "last_backup": $backup
}
JSON
