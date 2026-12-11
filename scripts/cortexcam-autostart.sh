#!/usr/bin/env bash
# CortexCam - jalankan otomatis setelah STB tersambung ke router.
# Pasang di cron @reboot atau init:
#   @reboot /root/cortexcam/scripts/cortexcam-autostart.sh >>/var/log/cortexcam-autostart.log 2>&1
set -u

REPO="${CORTEXCAM_REPO:-/root/cortexcam}"
PC_IP="${PC_TAILSCALE_IP:-}"
WAIT="${WAIT_SECONDS:-300}"

# Tunggu Tailscale peer Mini PC bila IP diberikan.
if [[ -n "$PC_IP" ]] && command -v tailscale >/dev/null 2>&1; then
  waited=0
  until tailscale status 2>/dev/null | grep -q "$PC_IP"; do
    sleep 5
    waited=$((waited + 5))
    [[ $waited -ge $WAIT ]] && break
  done
fi

# Tunggu jaringan lokal.
for _ in $(seq 1 60); do
  ping -c 1 -W 2 192.168.1.132 >/dev/null 2>&1 && break
  sleep 2
done

if [[ -d "$REPO" ]]; then
  cd "$REPO" || exit 0
  if [[ -x scripts/next-step.sh ]]; then
    bash scripts/next-step.sh
  fi
fi
exit 0