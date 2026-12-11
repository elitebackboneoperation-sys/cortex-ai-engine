# Otomasi Full Setup CortexCam

## RTSP
- Config: `cortex-ai-engine/config/endpoints.json` bagian `rtsp`.
- Isi URL dan transport di sana. Kredensial dibaca dari env `RTSP_USER` dan `RTSP_PASS`.
- Uji path dengan `scripts/dvr-rtsp-probe.sh` sebelum dipakai.

## Tailscale
- STB: `TS_AUTHKEY=... bash scripts/tailscale-stb-bootstrap.sh`
- Mini PC: set `$env:TS_AUTHKEY`, lalu jalankan `scripts/tailscale-pc-bootstrap.ps1`.
- Auth key disimpan di Freebuff Secrets, bukan di file.

## Auto-start saat STB tersambung router
- Pasang cron `@reboot` ke `scripts/cortexcam-autostart.sh`.
- Skrip menunggu peer Mini PC dan jaringan DVR, lalu menjalankan `scripts/next-step.sh`.

## Batas otomasi
- Login akun Xiaomi dan kode verifikasi tetap manual.
- RTSP/ONVIF harus diaktifkan di menu DVR dulu.
- Auto-kirim Telegram tetap butuh env `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CLIENT_CHAT_ID`.