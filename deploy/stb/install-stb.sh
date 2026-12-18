#!/usr/bin/env bash
# CortexCam Edge Node installer - STB Armbian (ZTE B860H) / Debian.
# Aman dijalankan ulang (idempotent). Mendukung STB baru maupun STB yang sudah ada.
#
# Pakai:
#   sudo bash install-stb.sh
#   sudo bash install-stb.sh --go2rtc-file /root/go2rtc_linux_arm64.zip
#   sudo bash install-stb.sh --keep-go2rtc-config
#   sudo bash install-stb.sh --skip-go2rtc
set -euo pipefail

PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="/opt/cortexcam"
UNIT_DIR="/etc/systemd/system"
GO2RTC_FILE=""
KEEP_GO2RTC_CFG=0
SKIP_GO2RTC=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --go2rtc-file) GO2RTC_FILE="${2:-}"; shift 2 ;;
    --keep-go2rtc-config) KEEP_GO2RTC_CFG=1; shift ;;
    --skip-go2rtc) SKIP_GO2RTC=1; shift ;;
    -h|--help)
      printf '%s\n' "CortexCam STB installer" \
        "  --go2rtc-file PATH      pakai arsip go2rtc lokal (instalasi offline)" \
        "  --keep-go2rtc-config    jangan timpa go2rtc.yaml yang sudah ada" \
        "  --skip-go2rtc           jangan pasang/aktifkan go2rtc" ; exit 0 ;;
    *) printf 'Argumen tidak dikenal: %s\n' "$1"; exit 2 ;;
  esac
done

log() { printf '[install] %s\n' "$*"; }
die() { printf '[GAGAL] %s\n' "$*" >&2; exit 1; }

[[ ${EUID:-1} -eq 0 ]] || die "Jalankan sebagai root (sudo)."
command -v python3 >/dev/null 2>&1 || die "python3 tidak ada. Pasang: apt install -y python3"

APP_SRC=""
for cand in "$PKG_DIR" "$PKG_DIR/../.."; do
  if [[ -f "$cand/edge_ingest_client.py" && -f "$cand/core/ingest_auth.py" ]]; then
    APP_SRC="$(cd "$cand" && pwd)"; break
  fi
done
[[ -n "$APP_SRC" ]] || die "Paket tidak lengkap: edge_ingest_client.py / core/ingest_auth.py tidak ditemukan."

case "$(uname -m)" in
  aarch64|arm64) ARCH="arm64" ;;
  armv7l|armv6l) ARCH="arm" ;;
  x86_64|amd64)  ARCH="amd64" ;;
  *) die "Arsitektur tidak dikenal: $(uname -m)" ;;
esac
log "Arsitektur: $ARCH | sumber app: $APP_SRC"

# --- 1. Struktur folder + aplikasi ---
mkdir -p "$DEST/app/core" "$DEST/app/config" "$DEST/app/logs" "$DEST/bin"
cp -f "$APP_SRC/edge_ingest_client.py" "$DEST/app/edge_ingest_client.py"
cp -f "$APP_SRC/core/ingest_auth.py" "$DEST/app/core/ingest_auth.py"
: > "$DEST/app/core/__init__.py"
if [[ -f "$APP_SRC/endpoints.stb.json" ]]; then
  cp -f "$APP_SRC/endpoints.stb.json" "$DEST/app/config/endpoints.json"
elif [[ -f "$APP_SRC/config/endpoints.json" ]]; then
  cp -f "$APP_SRC/config/endpoints.json" "$DEST/app/config/endpoints.json"
fi
for extra in check_stb_readiness.py; do
  for cand in "$APP_SRC/$extra" "$APP_SRC/deploy/stb/$extra"; do
    [[ -f "$cand" ]] && { cp -f "$cand" "$DEST/app/$extra"; break; }
  done
done
chmod +x "$DEST/app/edge_ingest_client.py"
log "Aplikasi disalin ke $DEST/app"

# --- 2. File .env (jangan timpa rahasia yang sudah ada) ---
ENV_TPL=""
for cand in "$PKG_DIR/.env.stb.example" "$APP_SRC/deploy/stb/.env.stb.example"; do
  [[ -f "$cand" ]] && { ENV_TPL="$cand"; break; }
done
if [[ ! -f "$DEST/.env" ]]; then
  [[ -n "$ENV_TPL" ]] || die ".env.stb.example tidak ditemukan di paket."
  cp -f "$ENV_TPL" "$DEST/.env"
  log ".env baru dibuat dari template - WAJIB diisi"
fi
chmod 600 "$DEST/.env"
if [[ -n "$ENV_TPL" ]]; then
  while IFS= read -r line; do
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    grep -q "^${key}=" "$DEST/.env" || printf '%s\n' "$line" >> "$DEST/.env"
  done < "$ENV_TPL"
fi

# --- 3. go2rtc ---
if [[ $SKIP_GO2RTC -eq 0 ]]; then
  if [[ -x "$DEST/bin/go2rtc" ]]; then
    log "go2rtc sudah terpasang di $DEST/bin/go2rtc"
  elif command -v go2rtc >/dev/null 2>&1; then
    ln -sf "$(command -v go2rtc)" "$DEST/bin/go2rtc"
    log "pakai go2rtc sistem: $(command -v go2rtc)"
  else
    ARCHIVE="$GO2RTC_FILE"
    if [[ -z "$ARCHIVE" ]]; then
      command -v curl >/dev/null 2>&1 || die "curl tidak ada. Pakai --go2rtc-file."
      ARCHIVE="/tmp/go2rtc_linux_${ARCH}.zip"
      log "Unduh go2rtc ($ARCH) ..."
      curl -fsSL -o "$ARCHIVE" "https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_${ARCH}.zip" \
        || die "Unduh go2rtc gagal. Salin arsip manual lalu pakai --go2rtc-file."
    fi
    [[ -f "$ARCHIVE" ]] || die "Arsip go2rtc tidak ada: $ARCHIVE"
    tmpd="$(mktemp -d)"
    if command -v unzip >/dev/null 2>&1; then
      unzip -oq "$ARCHIVE" -d "$tmpd"
    else
      python3 -m zipfile -e "$ARCHIVE" "$tmpd"
    fi
    install -m 0755 "$tmpd/go2rtc" "$DEST/bin/go2rtc"
    rm -rf "$tmpd"
    log "go2rtc dipasang di $DEST/bin/go2rtc"
  fi

  TPL=""
  for cand in "$PKG_DIR/go2rtc.yaml.tpl" "$APP_SRC/deploy/stb/go2rtc.yaml.tpl"; do
    [[ -f "$cand" ]] && { TPL="$cand"; break; }
  done
  if [[ -f "$DEST/go2rtc.yaml" && $KEEP_GO2RTC_CFG -eq 1 ]]; then
    log "go2rtc.yaml lama dipertahankan (--keep-go2rtc-config)"
  elif [[ -n "$TPL" ]]; then
    python3 - "$DEST/.env" "$TPL" "$DEST/go2rtc.yaml" <<'PY'
import sys
env_path, tpl_path, out_path = sys.argv[1:4]
env = {}
for line in open(env_path, encoding="utf-8").read().splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    env[k.strip()] = v.strip()
rows = []
for i in (1, 2, 3, 4):
    url = env.get(f"CAM{i}_RTSP_URL", "").strip()
    if not url:
        continue
    name = env.get(f"CAM{i}_NAME", "").strip() or f"kamera{i}"
    rows.append(f'  {name}: "{url}"')
if not rows:
    rows = ["  # belum ada kamera: isi CAM1_RTSP_URL di /opt/cortexcam/.env"]
tpl = open(tpl_path, encoding="utf-8").read()
open(out_path, "w", encoding="utf-8").write(tpl.replace("#__STREAMS__", "\n".join(rows)))
print("[install] go2rtc.yaml ditulis")
PY
    chmod 600 "$DEST/go2rtc.yaml"
  fi
fi

# --- 4. systemd service auto-start ---
UNIT_SRC=""
for cand in "$PKG_DIR" "$APP_SRC/deploy/stb"; do
  [[ -f "$cand/cortexcam-ingest.service" ]] && { UNIT_SRC="$cand"; break; }
done
[[ -n "$UNIT_SRC" ]] || die "File unit systemd tidak ada di paket."
install -m 0644 "$UNIT_SRC/cortexcam-ingest.service" "$UNIT_DIR/cortexcam-ingest.service"
if [[ $SKIP_GO2RTC -eq 0 && -f "$UNIT_SRC/cortexcam-go2rtc.service" ]]; then
  install -m 0644 "$UNIT_SRC/cortexcam-go2rtc.service" "$UNIT_DIR/cortexcam-go2rtc.service"
fi
systemctl daemon-reload
if [[ $SKIP_GO2RTC -eq 0 ]]; then
  systemctl enable --now cortexcam-go2rtc >/dev/null 2>&1 \
    || log "go2rtc belum aktif. Cek: journalctl -u cortexcam-go2rtc -n 30"
fi
systemctl enable cortexcam-ingest >/dev/null 2>&1 || true
systemctl restart cortexcam-ingest || log "ingest belum aktif. Cek: journalctl -u cortexcam-ingest -n 30"
log "Service terpasang: cortexcam-ingest, cortexcam-go2rtc"

# --- 5. Tailscale (opsional, dari TS_AUTHKEY di .env) ---
env_get() { grep -E "^$1=" "$DEST/.env" | tail -n1 | cut -d= -f2- | tr -d '\r'; }
TAILKEY="$(env_get TS_AUTHKEY)"
TSHOST="$(env_get TS_HOSTNAME)"
if [[ -n "$TAILKEY" ]]; then
  if ! command -v tailscale >/dev/null 2>&1; then
    if command -v curl >/dev/null 2>&1; then
      curl -fsSL https://tailscale.com/install.sh | sh || log "Instal Tailscale gagal - pasang manual"
    fi
  fi
  systemctl enable --now tailscaled >/dev/null 2>&1 || true
  tailscale up --authkey="$TAILKEY" --hostname="${TSHOST:-cortex-stb}" --accept-routes >/dev/null 2>&1 \
    || log "tailscale up gagal atau node sudah terdaftar"
  log "Tailscale IP: $(tailscale ip -4 2>/dev/null | head -1)"
else
  log "TS_AUTHKEY kosong - daftarkan Tailscale manual: tailscale up"
fi

# --- 6. Ringkasan ---
SITE_ID="$(env_get CORTEX_SITE_ID)"
TARGET="$(env_get CORTEX_TARGET_URL)"
TOKLEN="$(env_get CORTEX_INGEST_TOKEN | wc -c)"
printf '\n[install] Selesai.\n'
printf '  site_id   : %s\n' "${SITE_ID:-<KOSONG>}"
printf '  target    : %s\n' "${TARGET:-<KOSONG>}"
if [[ "${TOKLEN:-0}" -le 1 ]]; then
  printf '  token     : <KOSONG> - isi CORTEX_INGEST_TOKEN di /opt/cortexcam/.env\n'
else
  printf '  token     : terisi (%s karakter)\n' "$((TOKLEN - 1))"
fi
printf '\nLangkah berikutnya:\n'
printf '  1. Isi /opt/cortexcam/.env (SITE_ID, CORTEX_INGEST_TOKEN, CAM*_RTSP_URL).\n'
printf '  2. systemctl restart cortexcam-ingest\n'
printf '  3. python3 /opt/cortexcam/app/check_stb_readiness.py\n'
