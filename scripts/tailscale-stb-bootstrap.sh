#!/usr/bin/env bash
# CortexCam — bootstrap Tailscale di STB, lalu jalankan langkah berikutnya.
# Jalankan sebagai root di STB:
#   TS_AUTHKEY=tskey-auth-... bash scripts/tailscale-stb-bootstrap.sh
set -u

AUTHKEY="${TS_AUTHKEY:-}"
HOSTNAME="${TS_HOSTNAME:-cortex-stb}"
REPO="${CORTEXCAM_REPO:-/root/cortexcam}"

if [[ -z "$AUTHKEY" ]]; then
  echo "TS_AUTHKEY_MISSING"
  exit 2
fi

# Pasang Tailscale bila belum ada.
if ! command -v tailscale >/dev/null 2>&1; then
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://tailscale.com/install.sh | sh
  else
    echo "CURL_MISSING"
    exit 3
  fi
fi

# Jalankan daemon bila perlu.
if ! pgrep -x tailscaled >/dev/null 2>&1; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now tailscaled >/dev/null 2>&1 || true
  fi
  if ! pgrep -x tailscaled >/dev/null 2>&1; then
    tailscaled --state=/var/lib/tailscale/tailscaled.state \
      --socket=/var/run/tailscale/tailscaled.sock >/var/log/tailscaled.log 2>&1 &
    sleep 2
  fi
fi

tailscale up --authkey="$AUTHKEY" --hostname="$HOSTNAME" --accept-routes >/tmp/tailscale-up.log 2>&1
RC=$?
if [[ $RC -ne 0 ]]; then
  echo "TAILSCALE_UP_FAILED rc=$RC"
  tail -n 5 /tmp/tailscale-up.log
  exit $RC
fi

echo "TAILSCALE_OK $(tailscale ip -4 2>/dev/null | head -1)"

# Tunggu peer Mini PC (opsional).
PC_IP="${PC_TAILSCALE_IP:-}"
if [[ -n "$PC_IP" ]]; then
  for _ in $(seq 1 30); do
    tailscale status 2>/dev/null | grep -q "$PC_IP" && break
    sleep 2
  done
fi

# Jalankan langkah CortexCam berikutnya bila repo ada.
if [[ -d "$REPO" ]]; then
  cd "$REPO" || exit 0
  if [[ -x scripts/next-step.sh ]]; then
    bash scripts/next-step.sh
  fi
fi
exit 0