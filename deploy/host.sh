#!/bin/bash
set -euo pipefail
cd /opt/qq-call
test -S /run/qq-call/native || exit 1
docker inspect -f '{{.State.Running}}' napcat-astrbot | grep -qx true
img=$(docker inspect -f '{{.Image}}' napcat-astrbot)
exec docker run --rm --name qq-call-media --network container:napcat-astrbot --read-only \
  --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 \
  --log-opt max-size=2m --log-opt max-file=2 --pids-limit 224 --memory=460m --shm-size=80m --tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=128m \
  -e HOME=/tmp/qq-call -e PULSE_SERVER=unix:/run/qq-call/native -e XDG_SESSION_TYPE=x11 \
  -e KOISHI_RTC_QQ_BRIDGE_DIR=/rtc -e KOISHI_RTC_QQ_QQ_DIR=/opt/QQ \
  -e KOISHI_RTC_QQ_BRIDGE_TOKEN_FILE=/rtc/control.token -e KOISHI_RTC_QQ_AV_HOST_SUPERVISED=1 \
  -e KOISHI_RTC_QQ_PULSE_SOURCE=koishi_rtc_qq_mic_source -e KOISHI_RTC_QQ_PULSE_SINK=koishi_rtc_qq_speaker \
  -v /opt/qq-call/QQ:/opt/QQ:ro -v /opt/qq-call/host:/rtc:ro -v /run/qq-call:/run/qq-call:ro \
  --workdir /tmp --entrypoint /bin/sh "$img" -c 'umask 077; mkdir -p /tmp/qq-call; Xvfb :99 -screen 0 1024x768x24 -nolisten tcp -noreset & sleep 1; exec env DISPLAY=:99 LD_LIBRARY_PATH=/rtc/lib:/opt/QQ/resources/app/avsdk:/opt/QQ/resources/app/avsdk/bugly LD_PRELOAD=/rtc/qq-pulse-guard.so /opt/QQ/qq --no-sandbox --disable-gpu --disable-dev-shm-usage --user-data-dir=/tmp/qq-call/profile'
