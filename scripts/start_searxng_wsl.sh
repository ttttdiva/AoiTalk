#!/bin/sh
set -eu
printf "%s\n" "[SearXNG] Starting Docker service and waiting for readiness..."

/usr/bin/sudo -n /usr/bin/systemctl --no-block start docker.service
attempt=0
until /usr/bin/timeout 5 /usr/bin/docker info >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 60 ] || exit 1
    sleep 2
done

[ "$(/usr/bin/docker inspect --format '{{index .Config.Labels "com.aoitalk.owner"}}' aoitalk-searxng)" = 41_AoiTalk ]
/usr/bin/docker start aoitalk-searxng
printf "%s\n" "[SearXNG] Container started; waiting for container exit."
# An attached WSL command keeps the distribution alive with the local service.
exec /usr/bin/docker wait aoitalk-searxng
