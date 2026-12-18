# CLAUDE.md — EBO CortexCam (aturan terpadu)
Repo: `C:\Users\Lenovo_10FL\cortex-ai-engine` (Mini PC, Tailscale 100.108.104.80)
Revisi: 19 Desember 2026 (aturan terpadu; menggantikan revisi 13 Des). File ini satu-satunya sumber aturan. Persona Oyyo/Osso dan vault Obsidian mengikuti file ini.

## 0. Bisnis singkat
EBO TECH (merek toko "CCTV Net", Denpasar & Gianyar, Bali): jasa pasang & rawat CCTV dan jaringan internet untuk rumah, kantor, gudang, toko. Layanan pintar di atasnya: CortexCam (pantau & alert), NAAS (salinan rekaman), bot Telegram Oyyo untuk klien. Klien aktif: 2 (19 Des 2026). Angka proyek di situs CCTV Net hanya contoh, jangan dipakai sebagai fakta.

## 1. Komponen: AKTIF / RAPIKAN / HOLD
| Status | Komponen | Lokasi |
|---|---|---|
| AKTIF | CortexCam: motion watcher, go2rtc, dashboard 8787/8790, PTZ, jadwal privasi | Mini PC |
| AKTIF | Agent Oyyo: Telegram Owner + klien, kuota, laporan terjadwal | Mini PC |
| AKTIF | Agent Osso: asisten pribadi Owner + layar TV (port 8100, systemd `ebo-osso`) | STB 192.168.1.130 |
| AKTIF | STB: Pi-hole, Vaultwarden, Uptime Kuma (alat pantau tunggal) | STB |
| AKTIF | Tailscale + SSH (`ssh minipc`, `ssh stb`) dari laptop HYPE | semua |
| RAPIKAN | NAAS CCTV (salin rekaman site NVR) + Nextcloud: digabung jadi satu penyimpanan di Mini PC; Nextcloud juga untuk unggah otomatis foto/file HP Owner | laptop -> Mini PC |
| RAPIKAN | Obsidian vault = satu-satunya catatan teknis | Mini PC |
| AKTIF | Nginx Proxy Manager: pintu HTTPS ke Nextcloud untuk HP Owner (bukan tempat simpan data) | STB |
| HOLD | Agent Paula, Bell, Gina, Hydro, Buffy: hanya PERAN kerja, bukan program yang berjalan | - |
| HOLD | Jalur WhatsApp Slot 1-3 | - |
Komponen HOLD tidak boleh dijalankan, dijadwalkan, atau dipanggil kode tanpa persetujuan Owner.

## 2. Peran
- **Oyyo**: satu-satunya agen yang menjawab klien (CS rutin, status, foto/klip, jeda/lanjut rekaman) + laporan ke Owner. Identitas tetap Oyyo, tidak pernah mengaku Osso.
- **Osso**: asisten pribadi Owner saja (catatan, pengingat, agenda, status, /voice). Tidak melayani klien dan tidak membagi tugas ke agen lain.
- **Claude Code**: patch/audit kode, paket satu-klik, laporan ke Owner. Peran Paula/Bell/Gina/Hydro/Buffy (HOLD) dipakai sebagai cara berpikir, bukan proses.

## 3. Routing AI (satu tabel untuk semua agen)
- Owner: Claude Haiku API -> Groq -> xAI Grok.
- Klien: Groq -> xAI Grok -> balasan template dari telemetri. Haiku diblokir untuk klien.
- Ollama `qwen2.5:1.5b`: MATI secara bawaan. Hanya dipakai bila semua cloud gagal DAN `ALLOW_OLLAMA_FALLBACK=true`.
- Gemini/NVIDIA/DeepSeek/Hermes: mati (opt-in eksplisit saja).
- Kunci API hanya di `.env` Mini PC dan `/etc/ebo-osso/osso.env` STB. Kunci di tempat lain dicabut.

## 4. Klien & kuota (satu sumber)
- Kuota harian: `core/qa_quota_guard.py` (`CLIENT_DAILY_FREE_CHAT`, default 8, reset 00:00 WITA). Owner (`OWNER_TELEGRAM_IDS`, default 9176514333) tanpa batas.
- Batas per jam di `core/telegram_access.py` hanya anti-spam; pesan tolaknya harus menyebut alasannya.
- Kanal aktif: Telegram. WhatsApp: rencana (HOLD).

## 5. Izin & keamanan
- Pekerjaan yang diminta Owner: kerjakan langsung, backup dulu, lalu laporan akhir (otoritas penuh dari Owner 18 Des).
- Tetap WAJIB izin Owner: ubah/revoke token Telegram, sentuh container Docker STB, ganti login/password STB atau Mini PC, hapus data, API berbayar baru, kirim pesan keluar ke klien baru.
- Jangan cetak API key/token penuh. Jangan tulis kunci/password ke vault atau catatan.
- Privasi CCTV: stream RTSP 24 jam diproses lokal, tidak ke cloud. Hanya klip pendek lokal yang boleh dianalisis.
- Rekaman: rekaman ASLI di NVR/klien tidak pernah dihapus oleh bot atau skrip. Salinan NAAS boleh dihapus otomatis setelah masa simpan (90 hari) dan kuota per site. Permintaan hapus dari klien selalu `BLOCKED_NEEDS_OWNER_APPROVAL`.
- `core/guard.py` + kill switch `config/external_actions.json` tetap aktif.

## 6. Cara kerja kode
- Sumber utama kode: repo git di Mini PC. Commit sebelum dan sesudah perubahan. Paket zip hanya alat kirim, isinya ikut di-commit setelah dipasang.
- `python -m py_compile` sebelum restart. Backup file sebelum edit. File Windows CRLF, `.env` tanpa BOM.
- Emoji di `.py` pakai Unicode escape. Tanpa `parse_mode="HTML"`.
- Satu poller per bot (lock PID). Suara hanya lewat `/voice`.

## 7. Laporan
- Setiap pekerjaan selesai: laporan ke Owner, maksimal 5 baris: hasil, apa yang berubah, yang perlu Owner lakukan.
- Telegram: kartu checklist singkat tanpa tabel; laporan bertabel diekspor PDF (`sendDocument`).
- Format log: `[STATUS] | [ACTIVE AGENT: OYYO/OSSO] | [MODE] | [SKILL] | [SUMMARY]`.
- Owner awam: kirim paket satu-klik (.bat -> .ps1), bahasa sederhana.

## 8. Pemantauan
- Uptime Kuma di STB memantau: Oyyo (task CortexCam-OyyoTelegram), Osso :8100, dashboard 8787/8790, go2rtc, Nextcloud, dan setiap STB klien lewat Tailscale. Alarm ke Telegram Owner.
- STB klien: nama Tailscale `ebo-<site_id>`, terdaftar di `config/telegram_clients.json` dengan `site_id` yang sama.

## 9. Modul Kunci (referensi teknis)

### 9.1 PTZ 360° + Pause/Sleep (Hydro)
- Config: `config/cameras_ptz.json` — profil per kamera (xiaomi_cam1, xiaomi_cam2), protokol ONVIF, host/port dari env (tanpa password mentah), `home_position`, `sleep_position`, preset 1-3.
- Core: `core/ptz_control.py` — move 8 arah, home, zoom in/out, preset goto/save, auto-patrol 360°, mode pause/sleep (motor PTZ + AI pause). State disimpan di `logs/ptz_state.json`.
- Dashboard: `scripts/cortex_dashboard.py` — widget PTZ 360 Camera Control + tombol Pause/Sleep di kolom kiri bawah; endpoint terautentikasi `/api/ptz/status` (GET), `/api/ptz/move`, `/api/ptz/zoom`, `/api/ptz/preset`, `/api/ptz/patrol`, `/api/ptz/sleep` (POST). Polling on-demand, tanpa loop berat (ramah Intel G4400 / 8GB).

### 9.2 Per-User Privacy Schedule (CCTV)
- Config: `config/cctv_schedule.json` — jadwal nonaktif kamera global dan per-user (`user_schedules`).
- Core: `core/cctv_control.py` — `load_schedule`, `save_schedule`, `is_private_now(cam, user)`; menerapkan jendela privasi global atau per-user yang sedang aktif.
- Dashboard: panel Privacy & Controls; endpoint `/api/schedule` (GET/POST) per-user; snapshot go2rtc diblokir (403) saat privasi aktif.

### 9.3 Jaringan Lokal / NO_PROXY & _DIRECT_OPENER
- `core/handlers_internal.py`: `_LOCAL_NO_PROXY = (localhost, 127.0.0.1, 100.108.104.80)`; `_ensure_no_proxy()` menambah host ini ke env `NO_PROXY`/`no_proxy` (tanpa menimpa nilai yang ada); `_DIRECT_OPENER = build_opener(ProxyHandler({}))` mem-bypass proxy untuk panggilan lokal (go2rtc, Ollama, dashboard).
- `core/ptz_control.py`: `_DIRECT_OPENER` terpisah untuk panggilan HTTP ke kamera PTZ lokal.
- Tujuan: mencegah proxy Tailscale/Windows mengganggu komunikasi antar-service lokal.

### 9.4 Agent Oyyo Mode Interaktif (Living Interactive Agent)
- `agents/agent-oyyo.md`: persona operator lapangan (sadar waktu pagi/siang/sore/malam), gaya WA 3-5 baris, opsi tindak lanjut, guardrail, isolasi kanal.
- `core/oyyo_chat.py`: satu giliran chat. Intent `chat`/`status_query` dijawab langsung; `action_request` dipaksa `awaiting_approval` lewat `core/guard.py` + antrean `logs/pending_approval.jsonl` (tidak pernah dieksekusi modul ini). Kanal selain `agent_kerja`/`local_api`/`internal_ops` ditolak (`ISOLATION_VIOLATION`).
- `core/oyyo_telemetry.py`: snapshot baca-saja (port 8787/8790, stream go2rtc, event terakhir, jam).
- `core/session_memory.py`: memori 10 turn per `session_id` di `logs/sessions/<id>.jsonl`, dipangkas 200 baris, diredaksi.
- Routing (bila `ALLOW_CLOUD_AI=true`): Owner Claude Haiku API -> Groq -> xAI Grok; Klien Groq -> xAI Grok -> balasan template dari telemetri. Ollama hanya bila `ALLOW_OLLAMA_FALLBACK=true`. Rute aktif terlihat di `/model`.
- Uji: `python tests/test_oyyo_interactive.py`; coba manual: `python -m core.oyyo_chat --session owner --text "status mini pc" --dry-run`.

### 9.5 Layanan Telegram Agent Oyyo (Owner + Klien)
- `config/telegram_clients.json`: peta `chat_id` -> `role` (`owner`/`client`), `site_id`, `allowed_cameras`, `timezone`. `chat_id` boleh literal atau `chat_id_env`.
- `core/telegram_client.py`: Bot API via urllib (tanpa library baru). `core/telegram_access.py`: izin site + rate-limit 10 pesan/jam per klien. `core/oyyo_scope.py`: batas jasa + anti-SARA. `core/oyyo_media.py`: foto/klip + cek privasi + arsip. `core/oyyo_privacy.py`: pause + auto-resume. `core/oyyo_delete_guard.py`: blokir hapus rekaman.
- `oyyo_telegram_handler.py`: `--poll` (layanan), `--once` (Task Scheduler), `--dry-run`, `--chat-id ... --text ...` (uji lokal). `sendChatAction(typing)` dikirim segera agar pengirim tahu bot hidup.
- `oyyo_scheduler.py`: laporan 07:30, rekap 21:30, soft-selling Minggu 09:00 WITA. Idempoten lewat `logs/oyyo_schedule_state.json`, jendela kirim 3 jam.
- **Tata kelola akses klien (permanen):** kredensial inti hanya EBO/Admin atas persetujuan klien, akun `master_admin` EBO terpisah dan selalu aktif; klien boleh pause/resume rekaman dengan audit `logs/client_privacy_audit.jsonl`; hapus rekaman selalu `BLOCKED_NEEDS_OWNER_APPROVAL` + `[URGENT ALERT - RECORDING DELETE REQUEST]` ke Owner, dan bot tidak pernah menghapus berkas.
- Media: klip 12-15 detik (batas keras `core/report_policy.py`), berkas < 20 MB, setiap kirim dicatat di `logs/oyyo_telegram.jsonl`.
- Kirim ke klien tunduk kill switch `external_actions_enabled` di `config/external_actions.json`. Jalur Owner selalu hidup.
- Daftar task: `powershell -NoProfile -File scripts\Register-OyyoTelegram.ps1 -Validate` lalu `-Apply`.

## Memori Proyek (Obsidian Vault)
- Vault: `C:\Users\Lenovo_10FL\Obsidian\CortexCam-Memory` (format Markdown + YAML frontmatter + wiki-link `[[...]]`).
- Setiap commit baru atau perubahan besar WAJIB dicatat ke `02-Changelog.md` dan `00-Index.md` vault; perbarui `01-Keputusan-Teknis.md` dan `03-Todo-dan-Uji.md` bila relevan.
- Aturan lengkap: `docs/Aturan-Memori-Obsidian.md` dan `04-Aturan-Pemeliharaan.md` di vault. Dilarang menulis token/password/API key ke vault.

## Perbaikan 18 Desember 2026 (Oyyo vs Osso)
- **Akar masalah:** `agent_osso_bridge.py` memuat `.env` dari folder kerja (root repo) dan menimpa `.env` bridge, sehingga bridge Osso ikut polling bot Telegram Oyyo (`TELEGRAM_BOT_TOKEN`). Akibatnya balasan "Agent Osso" + MP3 (`sendAudio`, `TTS_ENABLED`) muncul di chat Oyyo dan dua poller saling rebut update (409).
- **Pemisahan:** bridge Osso hanya memakai `OSSO_TELEGRAM_BOT_TOKEN` / `EBO_TELEGRAM_BOT_TOKEN` / `TELEGRAM_BOT_TOKEN` dari `agent_osso_bridge/.env`. Jika sama dengan token Oyyo -> `TOKEN_CONFLICT`, poller Osso tidak dijalankan. State Osso di `agent_osso_bridge/logs` & `audio`, state Oyyo di `logs/`.
- **1 poller Oyyo + 1 bridge Osso:** lock PID `logs/oyyo_poller.lock` dan `agent_osso_bridge/logs/osso_bridge.lock`; instance kedua langsung keluar.
- **TTS:** chat biasa selalu teks. Suara hanya lewat `/voice <pertanyaan>` (Owner). Voice note masuk dibalas teks kecuali `OYYO_VOICE_REPLY_TO_VOICE_NOTE=true`. Bridge Osso: MP3 hanya untuk voice note atau `/voice`.
- **Identitas:** `IDENTITY_RULES` di prompt, riwayat yang mengaku Osso / berisi template laporan dibuang, balasan "saya Agent Osso" dikoreksi (`core/oyyo_chat.fix_identity`).
- **Laporan Pagi:** pemicu chat hanya `/laporan [pagi|siang|malam]` atau kalimat pendek (<= 5 kata) tanpa kata keluhan; persona tidak lagi memuat format laporan. Penjadwal mengirim ke Owner saja kecuali `OYYO_REPORT_TO_CLIENTS=true`.
- **Quota:** `core/qa_quota_guard.py` (`OWNER_TELEGRAM_IDS`, default 9176514333): Owner tanpa batas + boleh Haiku; klien kuota harian `CLIENT_DAILY_FREE_CHAT` (default 8), reset 00:00 WITA, Haiku diblokir.
- Uji: `python tests/test_oyyo_fix_20261218.py`, `python core/qa_quota_guard.py`.
- Bridge Osso: POST `/api/push` & `/api/test` hanya dari localhost atau header `X-EBO-Token` = `EBO_BRIDGE_API_TOKEN`. Watcher gerakan tidak lagi membaca `getUpdates` (`WATCHER_TELEGRAM_COMMANDS=false`).
- Modul tak terpakai dipindah ke `archive/core_unused/` (alias lama, oyyo_insight, oyyo_proactive, oyyo_memory, oyyo_security). File kembar di root dipindah ke `backup/`.
- Remote dari laptop HYPE: SSH key via Tailscale (`ssh minipc`), skrip `scripts/ebo_status.ps1` & `scripts/ebo_restart.ps1`.
