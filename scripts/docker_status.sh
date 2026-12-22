#!/bin/bash -p
# Docker containers: state, health, restarts, ports, and the CPU and memory they use. Only those
# fields: never the environment or the command line, where passwords tend to be. No arguments.
set -uo pipefail
# shellcheck source=scripts/lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

if ! command -v docker >/dev/null; then
  echo '{"installed":false,"running":false,"containers":[],"usage":[]}'
  exit 0
fi
if ! timeout 10 docker version >/dev/null 2>&1; then
  echo '{"installed":true,"running":false,"containers":[],"usage":[]}'
  exit 0
fi

join() { paste -sd, -; }
mapfile -t ids < <(docker ps -aq --no-trunc 2>/dev/null | head -100)
containers="" usage=""
if ((${#ids[@]})); then
  containers=$(docker inspect -f '{"name":{{json .Name}},"image":{{json .Config.Image}},"state":{{json .State.Status}},"health":{{with .State.Health}}{{json .Status}}{{else}}null{{end}},"exit_code":{{.State.ExitCode}},"out_of_memory":{{.State.OOMKilled}},"restarts":{{.RestartCount}},"started_at":{{json .State.StartedAt}},"ports":{{json .NetworkSettings.Ports}}}' \
    "${ids[@]}" 2>/dev/null | join)
  usage=$(timeout 15 docker stats --no-stream --format '{"name":{{json .Name}},"cpu":{{json .CPUPerc}},"memory":{{json .MemUsage}}}' 2>/dev/null | join)
fi
printf '{"installed":true,"running":true,"containers":[%s],"usage":[%s]}\n' "$containers" "$usage"
