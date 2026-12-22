#!/bin/bash -p
# Who logged in over SSH in the last 24 hours, how many attempts failed and from where, and the
# settings of sshd that matter most. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

# Only what a process of root logged as sshd: the kernel tells journald the user of each process, so
# nobody without privileges can write lines that pass for sshd's. The unit would be the obvious
# filter, but on a busy server journald sometimes finds out too late, once the process has ended.
#
# A client chooses the user name it tries, so the address of a failed attempt is read from the end of
# the line, which a made-up name can't reach. Except in the lines of 500 characters, which is where
# sshd cuts them: those may have lost their end. An accepted name is that of a real account.
# Each attempt logs several lines; the address and the port together identify it.
summary=$(
  journalctl _UID=0 SYSLOG_IDENTIFIER=sshd SYSLOG_IDENTIFIER=sshd-session --since "24 hours ago" \
    --no-pager --no-hostname -o short-iso -q 2>/dev/null | awk -v own="${SUDO_USER:-}" '
    { time = $1; message = $0; sub(/^[^ ]+ [^ ]+: /, "", message) }
    message ~ /^Accepted [^ ]+ for / && match(message, / from [^ ]+ port [0-9]+ ssh2/) {
      split(message, word, " "); split(substr(message, RSTART), address, " ")
      start = length("Accepted " word[2] " for ") + 1
      user = substr(message, start, RSTART - start)
      if (user == own) next # the connections of this same tool
      login = address[2] " " word[2] " " user
      times[login]++; last[login] = time
      next
    }
    length(message) < 500 &&
    message ~ /^(Failed |Invalid user |(Connection (closed|reset) by|Disconnected from) (authenticating|invalid) user )/ &&
    match(message, /[^ ]+ port [0-9]+( ssh2)?( \[preauth\])?$/) {
      split(substr(message, RSTART), word, " ")
      if (seen[word[1], word[3]]++) next
      failed++; attempts[word[1]]++
    }
    END {
      print "failed", failed + 0
      for (ip in attempts) { sources++; print "source", attempts[ip], ip }
      print "sources", sources + 0
      for (login in times) print "login", last[login], times[login], login
    }'
)

logins=""
while read -r _ last times ip method user; do
  is_uint "$times" || continue
  logins+="{\"user\":$(json_str "$user"),\"ip\":$(json_str "$ip"),\"method\":$(json_str "$method"),\"times\":$times,\"last\":$(json_str "$last")},"
done < <(grep '^login ' <<<"$summary" | sort -k2,2r | head -20)

top=""
while read -r _ times ip; do
  top+="{\"ip\":$(json_str "$ip"),\"attempts\":$times},"
done < <(grep '^source ' <<<"$summary" | sort -k2,2nr | head -10)

# The settings in force, includes and defaults resolved. Empty where sshd only starts on demand (the
# socket of Ubuntu 24.04) and nobody is connected, so null means "could not tell".
config=$(sshd -T 2>/dev/null)
setting() { json_str "$(awk -v key="$1" '$1 == key {$1 = ""; sub(/^ /, ""); printf "%s%s", comma, $0; comma = ", "}' <<<"$config")"; }
settings=null
[[ -n $config ]] && settings="{\"port\":$(setting port),\"permit_root_login\":$(setting permitrootlogin),\"password_authentication\":$(setting passwordauthentication),\"keyboard_interactive\":$(setting kbdinteractiveauthentication),\"max_auth_tries\":$(setting maxauthtries),\"allow_users\":$(setting allowusers),\"allow_groups\":$(setting allowgroups)}"

printf '{"hours":24,"logins":[%s],"failed_attempts":%s,"failed_from_ips":%s,"top_failed":[%s],"settings":%s}\n' \
  "${logins%,}" "$(uint_or_null "$(awk '$1 == "failed" {print $2}' <<<"$summary")")" \
  "$(uint_or_null "$(awk '$1 == "sources" {print $2}' <<<"$summary")")" "${top%,}" "$settings"
