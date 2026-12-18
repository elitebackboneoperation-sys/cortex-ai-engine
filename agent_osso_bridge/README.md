# Agent Osso Voice Bridge

Jembatan ringan (stdlib HTTP server) untuk EBO Command Center.

## Pasang di Mini PC (192.168.1.124)

1. Salin folder `agent_osso_bridge/` ke Mini PC.
2. `cd agent_osso_bridge && python -m venv .venv && .venv/Scripts/activate` (Windows) atau `source .venv/bin/activate` (Linux).
3. `pip install -r requirements.txt`
4. `cp .env.example .env` lalu isi:
   - `TELEGRAM_BOT_TOKEN` (dari @BotFather)
   - `EBO_OWNER_TELEGRAM_ID` (chat id Anda, cek di @userinfobot)
   - `GROQ_API_KEY` (untuk STT Whisper)
   - `XAI_API_KEY` (untuk Grok)
   - `STB_SSH_PASSWORD` atau `STB_METRICS_URL` (opsional, untuk metrics STB)
   - `TTS_ENABLED=true` bila ingin suara (butuh edge-tts)
5. Jalankan: `python agent_osso_bridge.py`
   - Dengarkan log: "EBO Bridge starting on 0.0.0.0:8100"
6. Pastikan firewall Mini PC membuka port 8100 untuk STB (192.168.1.130) dan LAN.

## Hubungkan Telegram Bot

- Buat bot baru di @BotFather, dapatkan token, isi `TELEGRAM_BOT_TOKEN`.
- Kirim pesan ke bot dari akun Owner; cek chat id di @userinfobot; isi `EBO_OWNER_TELEGRAM_ID`.
- Bot hanya memproses pesan dari chat id tersebut; pesan lain diabaikan.

## Uji 1 perintah suara (HP -> TV)

1. Pastikan TV dashboard berjalan di STB: `docker compose up -d` di folder `deploy/ebo_command_center`.
   - Buka di browser TV: http://192.168.1.130:8091 (atau via Tailscale).
2. Dari HP, kirim voice note ke bot Telegram: "status mini pc dan pi-hole".
3. Di TV, hologram Agent Osso berubah ke state Active (bercahaya + gelombang suara), teks balasan muncul, dan suara diputar jika tab TV sudah diberi izin audio (klik "Aktifkan Suara TV" sekali).
4. Log aktivitas di panel kanan bertambah.
5. Bot Telegram membalas teks (+ audio jika TTS aktif).

## Endpoint bridge (untuk TV / uji manual)

- GET  /api/health
- GET  /api/events?since=<id>
- GET  /api/stb/metrics
- GET  /api/network/health
- GET  /api/tailscale
- GET  /api/activity
- GET  /audio/<file>
- POST /api/test  body: {"text": "..."}  (uji tanpa Telegram)
- POST /api/push  body: {"status":"speaking","message":"...","audio_url":"..."}

## Catatan

- Tidak mengubah go2rtc.yaml, Portainer, Pi-hole, Uptime Kuma.
- Backup sebelum deploy: simpan konfigurasi STB yang ada.
- STT memakai Groq Whisper (butuh GROQ_API_KEY). Grok memakai XAI_API_KEY.
- Metrics STB: isi STB_SSH_PASSWORD (root STB) atau jalankan exporter dan isi STB_METRICS_URL.
- Audio TV memerlukan gestur pengguna (klik "Aktifkan Suara TV") agar browser mengizinkan autoplay.
