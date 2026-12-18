#!/usr/bin/env bash
# CortexCam zero-touch deployment - STB Armbian (Edge Node).
# Dijalankan dari Git Bash / WSL / Linux (laptop atau Mini PC).
#
# Skrip ini TIDAK menyimpan token, password, atau kredensial.
# Token diambil dari --ingest-token atau environment CORTEX_INGEST_TOKEN.
# Token hanya dikirim ke STB lewat stdin, tidak lewat argumen perintah.
#
# Contoh:
#   ./zero_touch_deploy.sh --stb-host 192.168.1.50 --site-id SITE-001 \
#     --ingest-token "$TOKEN" --rtsp-url "rtsp://user:pass@192.168.1.60:554/stream1"
#
#   CORTEX_INGEST_TOKEN=xxxx ./zero_touch_deploy.sh -StbHost stb-klien-01 \
#     -SiteId SITE-001 -RtspUrl rtsp://192.168.1.60:554/stream1 -TsAuthKey tskey-xxxx
set -euo pipefail

STB_HOST="stb-klien-01"
SITE_ID=""
INGEST_TOKEN="${CORTEX_INGEST_TOKEN:-}"
RTSP_URL=""
SSH_USER="root"
TS_AUTHKEY=""
INGEST_ENDPOINT="http://100.108.104.80:8787/ingest"
PKG_PATH=""
GO2RTC_PATH=""
SSH_KEY="${CORTEX_SSH_KEY:-}"
SSH_PORT=""
SKIP_READINESS=0

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SSH_OPTS=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=12)

log()  { printf '[zt] %s\n' "$*"; }
warn() { printf '[zt] PERINGATAN: %s\n' "$*" >&2; }
die()  { printf '[zt] GAGAL: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Pakai: zero_touch_deploy.sh --site-id SITE-001 --ingest-token TOKEN --rtsp-url URL [opsi]

Wajib:
  --site-id,     -SiteId        ID lokasi klien, mis. SITE-001
  --ingest-token,-IngestToken   token ingest site (boleh dari env CORTEX_INGEST_TOKEN)
  --rtsp-url,    -RtspUrl       URL RTSP kamera klien

Opsional:
  --stb-host,    -StbHost       IP lokal atau hostname Tailscale STB (default stb-klien-01)
  --ssh-user,    -SshUser       user SSH STB (default root)
  --ts-authkey,  -TsAuthKey     auth key Tailscale bila STB belum terdaftar
  --ingest-endpoint             target receiver (default http://100.108.104.80:8787/ingest)
  --package                     tarball lokal (default dist/cortexcam-stb-edge.tar.gz)
  --go2rtc-file                 arsip go2rtc lokal (default: cari di dist/)
  --ssh-key                     file kunci SSH (boleh dari env CORTEX_SSH_KEY)
  --port                        port SSH STB (default 22)
  --skip-readiness              lewati check_stb_readiness.py --send-test
  -h, --help                    tampilkan bantuan ini
USAGE
}

need_val() { [[ -n "${2:-}" ]] || die "Opsi $1 butuh nilai."; }

while [[ $# -gt 0 ]]; do
  raw="$1"; name="${raw%%=*}"
  val=""
  if [[ "$raw" == *=* ]]; then val="${raw#*=}"; shift; else name="$raw"; shift; fi
  name="${name#--}"; name="${name#-}"; name="${name,,}"; name="${name//_/-}"
  case "$name" in
    stb-host)        [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; STB_HOST="$val" ;;
    site-id)         [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; SITE_ID="$val" ;;
    ingest-token)    [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; INGEST_TOKEN="$val" ;;
    rtsp-url)        [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; RTSP_URL="$val" ;;
    ssh-user)        [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; SSH_USER="$val" ;;
    ts-authkey)      [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; TS_AUTHKEY="$val" ;;
    ingest-endpoint) [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; INGEST_ENDPOINT="$val" ;;
    package)         [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; PKG_PATH="$val" ;;
    go2rtc-file)     [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; GO2RTC_PATH="$val" ;;
    ssh-key)         [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; SSH_KEY="$val" ;;
    port)            [[ -n "$val" ]] || { need_val "$raw" "${1:-}"; val="$1"; shift; }; SSH_PORT="$val" ;;
    skip-readiness)  SKIP_READINESS=1 ;;
    h|help)          usage; exit 0 ;;
    *) die "Opsi tidak dikenal: $raw (pakai --help)" ;;
  esac
done

# --- Validasi parameter ---
[[ -n "$SITE_ID" ]]     || die "SiteId kosong. Contoh: --site-id SITE-001"
[[ -n "$INGEST_TOKEN" ]] || die "IngestToken kosong. Isi --ingest-token atau env CORTEX_INGEST_TOKEN."
[[ -n "$RTSP_URL" ]]    || die "RtspUrl kosong. Contoh: --rtsp-url rtsp://192.168.1.60:554/stream1"
[[ "$SITE_ID" =~ ^[A-Za-z0-9._-]+$ ]] || die "SiteId hanya boleh huruf, angka, titik, garis bawah, strip."
[[ "$INGEST_ENDPOINT" == *:8787/ingest ]] || warn "Endpoint bukan port 8787/ingest: $INGEST_ENDPOINT"

# --- Lokasi paket ---
if [[ -z "$PKG_PATH" ]]; then
  for cand in "$REPO_ROOT/dist/cortexcam-stb-edge.tar.gz" "$REPO_ROOT/../dist/cortexcam-stb-edge.tar.gz"; do
    [[ -f "$cand" ]] && { PKG_PATH="$cand"; break; }
  done
fi
[[ -n "$PKG_PATH" && -f "$PKG_PATH" ]] || die "Tarball tidak ada. Buat: bash deploy/stb/build-package.sh, atau pakai --package."
log "Paket: $PKG_PATH ($(wc -c < "$PKG_PATH") byte)"

if [[ -z "$GO2RTC_PATH" ]]; then
  for cand in "$REPO_ROOT"/dist/go2rtc_linux_arm64.zip "$REPO_ROOT"/dist/go2rtc_linux_arm.zip; do
    [[ -f "$cand" ]] && { GO2RTC_PATH="$cand"; break; }
  done
fi
if [[ -n "$GO2RTC_PATH" ]]; then
  [[ -f "$GO2RTC_PATH" ]] || die "Arsip go2rtc tidak ada: $GO2RTC_PATH"
  log "go2rtc lokal: $GO2RTC_PATH"
else
  log "Arsip go2rtc tidak ada di dist/ - STB akan mengunduh go2rtc dari internet"
fi

TARGET="${SSH_USER}@${STB_HOST}"
[[ -n "$SSH_PORT" ]] && SSH_OPTS+=(-p "$SSH_PORT")
[[ -n "$SSH_KEY" ]] && SSH_OPTS+=(-i "$SSH_KEY")

ssh_cmd() { ssh "${SSH_OPTS[@]}" "$TARGET" "$@"; }
scp_cmd() { scp "${SSH_OPTS[@]}" "$@"; }
SUDO="sudo -n"
TS_HOSTNAME="${SITE_ID}-stb"
REMOTE_PKG="/tmp/cortexcam-stb-edge.tar.gz"
REMOTE_GO2RTC=""
[[ -n "$GO2RTC_PATH" ]] && REMOTE_GO2RTC="/tmp/$(basename "$GO2RTC_PATH")"
ENVF="/tmp/cortexcam-env-$$.new"

# --- 1. Cek koneksi SSH ---
log "Cek SSH ke $TARGET ..."
if ! ssh_cmd "echo SSH_OK" 2>/dev/null | grep -q SSH_OK; then
  die "SSH ke $TARGET gagal. Cek IP/hostname, kunci SSH (--ssh-key), dan user. Untuk STB baru: ssh-copy-id $TARGET"
fi
log "SSH terhubung"

PRE="$(ssh_cmd "uname -m; command -v python3 || echo NO_PYTHON; command -v tar || echo NO_TAR; command -v tailscale || echo NO_TS; ${SUDO} true 2>/dev/null && echo SUDO_OK || echo SUDO_NO")"
grep -q NO_PYTHON <<<"$PRE" && die "python3 tidak ada di STB. Pasang: sudo apt install -y python3"
grep -q NO_TAR <<<"$PRE" && die "tar tidak ada di STB."
grep -q SUDO_OK <<<"$PRE" || warn "sudo -n gagal (butuh password?). Skrip tetap lanjut, mungkin berhenti di langkah sudo."
log "Arsitektur STB: $(head -1 <<<"$PRE")"

# --- 2. Kirim file .env lewat stdin (token tidak masuk argumen perintah) ---
ENV_TEXT="# CortexCam STB edge node - dibuat otomatis oleh zero_touch_deploy pada $(date -u +%Y-%m-%dT%H:%M:%SZ)
# Kunci utama dibaca oleh edge_ingest_client.py. Kunci alias untuk alat lain.
CORTEX_SITE_ID=${SITE_ID}
SITE_ID=${SITE_ID}
CORTEX_TARGET_URL=${INGEST_ENDPOINT}
INGEST_ENDPOINT=${INGEST_ENDPOINT}
CORTEX_INGEST_TOKEN=${INGEST_TOKEN}
CAM1_RTSP_URL=${RTSP_URL}
CAM1_NAME=kamera1
RTSP_URL=${RTSP_URL}
TS_AUTHKEY=${TS_AUTHKEY}
TS_HOSTNAME=${TS_HOSTNAME}
CORTEX_QUEUE_MAX=5000
CORTEX_HEARTBEAT=300"
printf '%s\n' "$ENV_TEXT" | ssh_cmd "umask 077; cat > ${ENVF} && echo ENV_WRITTEN" | grep -q ENV_WRITTEN \
  || die "Gagal menulis $ENVF di STB."
log "Konfigurasi sementara dikirim ke $ENVF (izin 600)"

# --- 3. Tailscale (opsional) ---
if [[ -n "$TS_AUTHKEY" ]]; then
  log "Daftarkan Tailscale sebagai ${TS_HOSTNAME} bila belum aktif ..."
  ssh_cmd "ENVF='${ENVF}' HOSTNAME_TS='${TS_HOSTNAME}' bash -s" <<'TS'
set -u
KEY="$(sed -n 's/^TS_AUTHKEY=//p' "$ENVF" | head -1)"
if [ -z "$KEY" ]; then echo "[ts] TS_AUTHKEY kosong, lewati"; exit 0; fi
if ! command -v tailscale >/dev/null 2>&1; then
  echo "[ts] tailscale belum ada, pasang ..."
  (curl -fsSL https://tailscale.com/install.sh | sh) || { echo "[ts] gagal pasang tailscale"; exit 0; }
fi
sudo -n systemctl enable --now tailscaled >/dev/null 2>&1 || true
sudo -n tailscale up --authkey="$KEY" --hostname="$HOSTNAME_TS" --accept-routes \
  || echo "[ts] tailscale up gagal atau node sudah terdaftar"
echo "[ts] IP: $(sudo -n tailscale ip -4 2>/dev/null | head -1)"
TS
else
  log "TsAuthKey kosong - lewati pendaftaran Tailscale"
fi

# --- 4. Salin paket ke STB ---
log "Salin paket ke STB ..."
scp_cmd "$PKG_PATH" "$TARGET:$REMOTE_PKG" >/dev/null || die "scp tarball gagal."
if [[ -n "$REMOTE_GO2RTC" ]]; then
  scp_cmd "$GO2RTC_PATH" "$TARGET:$REMOTE_GO2RTC" >/dev/null || die "scp go2rtc gagal."
fi
log "Paket tersalin ke $REMOTE_PKG"

# --- 5. Pasang di STB, lalu verifikasi ---
log "Pasang aplikasi, .env, service systemd, dan verifikasi di STB ..."
set +e
ssh_cmd "${SUDO} bash -s -- '${REMOTE_PKG}' '${REMOTE_GO2RTC}' '${ENVF}' '${SITE_ID}' '${SKIP_READINESS}'" <<'DEPLOY'
set -u
PKG="$1"; GO="$2"; ENVF="$3"; SITE="$4"; SKIP="$5"
FAIL=0
say() { printf '[stb] %s\n' "$*"; }

# a) Ekstrak paket ke /opt/cortexcam/app
mkdir -p /opt/cortexcam/app
if ! tar -xzf "$PKG" -C /opt/cortexcam/app; then say "GAGAL ekstrak $PKG"; exit 1; fi
say "Paket diekstrak ke /opt/cortexcam/app"

# b) Tulis .env secara atomik
if [ ! -s "$ENVF" ]; then say "GAGAL: file .env sementara kosong"; exit 1; fi
install -m 600 -o root -g root "$ENVF" /opt/cortexcam/.env.new || { say "GAGAL tulis /opt/cortexcam/.env.new"; exit 1; }
mv -f /opt/cortexcam/.env.new /opt/cortexcam/.env
rm -f "$ENVF"
ln -sfn ../.env /opt/cortexcam/app/.env
say ".env terpasang (600) dan /opt/cortexcam/app/.env -> ../.env"

# c) Jalankan installer non-interaktif
GOARG=""
[ -n "$GO" ] && GOARG="--go2rtc-file $GO"
# shellcheck disable=SC2086
if ! bash /opt/cortexcam/app/install-stb.sh $GOARG; then
  say "GAGAL: install-stb.sh keluar dengan error"; exit 1
fi
say "install-stb.sh selesai"

# d) Service harus active (running) dan enabled
systemctl daemon-reload
systemctl enable cortexcam-go2rtc cortexcam-ingest >/dev/null 2>&1 || true
systemctl restart cortexcam-go2rtc >/dev/null 2>&1 || true
systemctl restart cortexcam-ingest >/dev/null 2>&1 || true
sleep 6
for U in cortexcam-go2rtc cortexcam-ingest; do
  ACT="$(systemctl is-active "$U" 2>/dev/null || true)"
  ENA="$(systemctl is-enabled "$U" 2>/dev/null || true)"
  if [ "$ACT" = "active" ] && [ "$ENA" = "enabled" ]; then
    say "SERVICE $U: active (running), enabled"
  else
    say "SERVICE $U: GAGAL (is-active=$ACT, is-enabled=$ENA)"
    FAIL=1
  fi
done

# e) Readiness + kirim 1 event uji
if [ "$SKIP" = "1" ]; then
  say "Readiness dilewati (--skip-readiness)"
else
  say "Jalankan check_stb_readiness.py --send-test ..."
  python3 /opt/cortexcam/app/check_stb_readiness.py --send-test
  RC=$?
  [ "$RC" -eq 0 ] || { say "Readiness keluar dengan kode $RC"; FAIL=1; }
fi

# f) Uji HTTP langsung, tampilkan kode status
CODE="$(python3 - <<'PY'
import json, urllib.request, urllib.error
env = {}
for ln in open("/opt/cortexcam/.env", encoding="utf-8", errors="replace"):
    ln = ln.strip()
    if not ln or ln.startswith("#") or "=" not in ln:
        continue
    k, v = ln.split("=", 1)
    env[k.strip()] = v.strip()
site = env.get("CORTEX_SITE_ID") or env.get("SITE_ID", "")
url = env.get("CORTEX_TARGET_URL") or env.get("INGEST_ENDPOINT", "")
token = env.get("CORTEX_INGEST_TOKEN", "")
body = json.dumps({"site_id": site, "camera_id": "zero-touch",
                   "event": "deploy_check", "source_node": "zero-touch"}).encode()
req = urllib.request.Request(url, data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "X-Ingest-Token": token})
try:
    with urllib.request.urlopen(req, timeout=20) as r:
        print(r.status)
except urllib.error.HTTPError as e:
    print(e.code)
    print("[http] " + e.read()[:200].decode("utf-8", "replace"), flush=True)
except Exception as e:
    print(0)
    print("[http] " + type(e).__name__ + ": " + str(e), flush=True)
PY
)"
CODE="$(printf '%s' "${CODE:-0}" | head -1)"
say "HTTP ke receiver: ${CODE:-0}"
case "${CODE:-0}" in
  200) say "HASIL AKHIR: HTTP 200 OK - event uji diterima receiver Mini PC" ;;
  400) say "HASIL AKHIR: HTTP 400 - site_id tidak dikirim/tidak valid"; FAIL=1 ;;
  401) say "HASIL AKHIR: HTTP 401 - token tidak cocok dengan Mini PC"; FAIL=1 ;;
  403) say "HASIL AKHIR: HTTP 403 - site_id belum terdaftar di config/endpoints.json Mini PC"; FAIL=1 ;;
  0)   say "HASIL AKHIR: receiver tidak terjangkau (cek Tailscale, firewall, port 8787)"; FAIL=1 ;;
  *)   say "HASIL AKHIR: HTTP ${CODE} - cek journalctl -u cortexcam-ingest -n 50"; FAIL=1 ;;
esac

# g) Ringkasan log singkat
say "--- 15 baris log terakhir cortexcam-ingest ---"
journalctl -u cortexcam-ingest -n 15 --no-pager 2>/dev/null || true
exit "$FAIL"
DEPLOY

RC=$?
printf '\n'
if [[ $RC -eq 0 ]]; then
  log "SELESAI: STB ${SITE_ID} terpasang, service aktif, kiriman uji HTTP 200."
else
  die "Deployment ${SITE_ID} selesai dengan masalah (kode $RC). Cek pesan [stb] di atas."
fi
