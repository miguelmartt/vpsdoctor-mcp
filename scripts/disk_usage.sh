#!/bin/bash -p
# What takes up the space: the biggest folders (four levels down) and the biggest files of each local
# disk. On a big server it can take most of a minute, at the lowest priority. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

min_kb=102400 # 100 MB: anything smaller is not what fills a disk
mounts=() complete=true
while read -r _ _ _ _ _ mount; do
  [[ -d $mount ]] && mounts+=("$mount")
done < <(local_disks)

# Runs a command that prints "<KB> TAB … NUL" records, and leaves the biggest ones in $biggest. The
# names end in NUL because a file name can have anything else in it, line breaks too.
biggest=()
keep_biggest() { # <how many> <seconds> <command…>
  local count=$1 seconds=$2 record
  shift 2
  local -a records=()
  while IFS= read -r -d '' record; do
    if [[ $record == timeout ]]; then
      complete=false
    elif is_uint "${record%%$'\t'*}" && ((${record%%$'\t'*} >= min_kb)); then
      records+=("$record")
    fi
  done < <(
    timeout "$seconds" nice -n 19 "$@" 2>/dev/null
    (($? == 124)) && printf 'timeout\0'
  )
  biggest=()
  ((${#records[@]})) || return 0
  mapfile -d '' -t biggest < <(printf '%s\0' "${records[@]}" | sort -z -k1,1nr | head -z -n "$count")
}

folders="" files=""
keep_biggest 30 30 du -x -k -0 --max-depth=4 "${mounts[@]}"
for record in "${biggest[@]}"; do
  folders+="{\"path\":$(json_str "${record#*$'\t'}"),\"size_mb\":$((${record%%$'\t'*} / 1024))},"
done
keep_biggest 15 15 find "${mounts[@]}" -xdev -type f -size +100M -printf '%k\t%TY-%Tm-%Td\t%p\0'
for record in "${biggest[@]}"; do
  IFS=$'\t' read -r -d '' size modified path <<<"$record"
  files+="{\"path\":$(json_str "${path%$'\n'}"),\"size_mb\":$((size / 1024)),\"modified\":$(json_str "$modified")},"
done
printf '{"folders":[%s],"files":[%s],"complete":%s}\n' "${folders%,}" "${files%,}" "$complete"
