# Paket Deployment STB Armbian - CortexCam Edge Node

Paket untuk memasang STB Armbian (ZTE B860H) di lokasi klien. STB mengirim event
kamera ke receiver Mini PC lewat Tailscale, port 8787.

## Isi paket

| Berkas | Fungsi |
|---|---|
| `install-stb.sh` | Pemasang idempotent: go2rtc, app, systemd, Tailscale |
| `edge_ingest_client.py` | Klien ingest: site_id, token, antrean offline, retry otomatis |
| `core/ingest_auth.py` | Pembaca token dari environment |
| `config/endpoints.json` | Endpoint STB (dibuat dari `endpoints.stb.json`) |
| `endpoints.stb.json` | Endpoint khusus STB: `http://100.108.104.80:8787/ingest` |
| `.env.stb.example` | Template konfigurasi (SITE_ID, token, RTSP) |
| `cortexcam-ingest.service` | Service auto-start klien ingest (mode daemon) |
| `cortexcam-go2rtc.service` | Service auto-start go2rtc |
| `go2rtc.yaml.tpl` | Template stream go2rtc (diisi dari `.env`) |
| `check_stb_readiness.py` | Cek kesiapan STB, keluar 0 bila semua kritis lulus |

Paket tidak memuat data pribadi owner. Token tidak ada di dalam paket.

## Pasang di STB baru

```bash
# 1. Salin paket ke STB, lalu:
tar -xzf cortexcam-stb-edge.tar.gz -C /root/cortexcam-stb
cd /root/cortexcam-stb
sudo bash install-stb.sh

# 2. Isi konfigurasi (SITE_ID, token, URL RTSP):
sudo nano /opt/cortexcam/.env
sudo systemctl restart cortexcam-ingest

# 3. Cek kesiapan:
sudo python3 /opt/cortexcam/app/check_stb_readiness.py --send-test
```

## Pasang di STB yang sudah ada (go2rtc sudah jalan)

```bash
sudo bash install-stb.sh --keep-go2rtc-config
sudo bash install-stb.sh --skip-go2rtc   # bila go2rtc diurus manual
sudo bash install-stb.sh --go2rtc-file /root/go2rtc_linux_arm64.zip  # tanpa internet
```

`install-stb.sh` tidak menimpa `.env` yang sudah ada. Hanya key yang belum ada
yang ditambahkan.

## Token per lokasi

- Setiap lokasi klien punya `CORTEX_SITE_ID` dan `CORTEX_INGEST_TOKEN` sendiri.
- Token dibuat owner di Mini PC: environment variable User
  `CORTEX_INGEST_TOKEN_<SITE_ID>` (contoh `CORTEX_INGEST_TOKEN_SITE_001`).
- Nama variabel didaftarkan di `config/endpoints.json` Mini PC, blok
  `ingest.sites.<SITE_ID>.token_env`.
- Receiver menolak event tanpa `site_id` (400) dan site tak terdaftar (403).

## Uji manual

```bash
# Kirim 1 event
cd /opt/cortexcam/app && sudo -E python3 edge_ingest_client.py --event motion_detected

# Lihat antrean offline
wc -l /opt/cortexcam/app/logs/offline_queue.jsonl

# Paksa kirim ulang antrean
sudo -E python3 /opt/cortexcam/app/edge_ingest_client.py --flush-only

# Log service
journalctl -u cortexcam-ingest -n 50 --no-pager
journalctl -u cortexcam-go2rtc -n 50 --no-pager
```

## Jika koneksi putus

- Klien berjalan di mode `--daemon`. Event masuk antrean lokal, lalu dikirim
  ulang otomatis dengan backoff 15 detik sampai 300 detik.
- Antrean disimpan di `logs/offline_queue.jsonl` dan bertahan setelah reboot.
- Batas antrean: `CORTEX_QUEUE_MAX` (default 5000, event tertua dibuang dulu).

## Masalah umum

| Gejala | Cek |
|---|---|
| `401 unauthorized` | Token di `.env` beda dengan env Mini PC untuk site itu |
| `400 missing site_id` | `CORTEX_SITE_ID` kosong di `.env` |
| `403 unknown site_id` | `site_id` belum terdaftar di `config/endpoints.json` Mini PC |
| Port 8787 tidak terjangkau | `tailscale status`, lalu `curl http://100.108.104.80:8787` |
| go2rtc mati | `journalctl -u cortexcam-go2rtc -n 50` |
