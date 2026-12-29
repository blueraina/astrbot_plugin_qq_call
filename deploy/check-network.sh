#!/bin/bash
# If Docker replaces the network namespace of an already running NapCat,
# reattach ONLY Alice's media sidecar. Never start, stop or login QQ here.
set -eu
systemctl is-active --quiet alice-rtc-host || exit 0
container_ns() {
    local pid
    pid=$(docker inspect -f '{{.State.Pid}}' "$1" 2>/dev/null) || return 1
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    readlink "/proc/$pid/ns/net"
}
n=$(container_ns napcat-astrbot) || exit 0
h=$(container_ns alice-qq-media) || exit 0
if [[ "$n" != "$h" ]]; then
    sleep 2
    [[ "$n" == "$(container_ns napcat-astrbot)" && "$h" == "$(container_ns alice-qq-media)" ]] || exit 0
    systemctl try-restart alice-rtc-host
fi
