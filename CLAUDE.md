# CLAUDE.md — CortexCam AI / Agent Osso (Hermes Engine)
Repo Lokasi: `C:\Users\Lenovo_10FL\cortex-ai-engine` (Mini PC, Tailscale 100.108.104.80)
Revisi: 13 Desember 2026 (Sinkronisasi 7-Agent: 3 Belakang Layar + 4 Lapangan)

## 1. Tim 7-Agent & Pembagian Peran

### 3 Agent Belakang Layar (Back Office)
- **Agent Paula (Direct Owner Advisor & Chief Director):**
  - Model: Gemini 4 Hydrogen / Grok.
  - Peran: Penasihat langsung pemilik, arah strategis, arbitrase prioritas, putusan akhir dan review hasil.
- **Agent Hydro (Perancang Eskalasi Kode Web & Front Design):**
  - Model: Claude Code CLI (`Claude Sonnet 5` / `Claude Opus`).
  - Peran: Perancang eskalasi kode web, front design, integrasi widget PTZ 360, review UI/UX dan refactor frontend.
- **Agent Buffy (Perapi Struktur File & Integrator Lokal):**
  - Model: Claude Code CLI (`Claude Sonnet 5`).
  - Peran: Perapi struktur file, integrasi lokal, sinkronisasi konfigurasi, wiring modul.

### 4 Agen Lapangan (Field)
- **Agent Osso (Personal Assistant & Hermes Router):**
  - Model: Hermes Agent Framework + DeepSeek + Ollama lokal (offline fallback).
  - Peran: Asisten pribadi utama Owner/Admin (Voice Print Lock), router awal di Mini PC (`192.168.1.124`) & STB Armbian (`192.168.1.130`), pemuat *heavy skills* on-demand.
  - Jalur WhatsApp: Slot 1 Pribadi (voice diizinkan, owner only).
- **Agent Bell (Central Manager & Customer Service):**
  - Model: Gemini 4 Hydrogen / Grok.
  - Peran: Pengambil keputusan strategis, pertimbangan risiko, evaluasi hasil, approval eskalasi, CS klien kompleks (teks), dan sapaan/cek kabar terukur.
  - Jalur WhatsApp: Slot 3 Klien (Official API, text_only=True).
- **Agent Gina (Eksekutor Coding & Emergency Repair):**
  - Model: Claude Code CLI (`Claude Sonnet 5` / `Claude Opus`) + Token Saver (`CodeGraph`, `RTK`, `Headroom`, `Caveman Prompting`).
  - Peran: Modifikasi/pembangunan modul Python/Bash (`event_consumer.py`, `core/guard.py`, FFmpeg/RTSP), debugging darurat lintas file.
- **Agent Oyyo (Operational Worker, Log Parser & Failover Runner):**
  - Model: Owner Claude Haiku API -> Groq -> xAI Grok; Klien Groq -> xAI Grok; Ollama lokal (`qwen2.5:1.5b`) terkunci kecuali `ALLOW_OLLAMA_FALLBACK=true`.
  - Peran: Tugas rutin bervolume tinggi (log check 30 menit, parsing MikroTik/Ruijie/Armbian, ping health check), CS klien rutin bersama Bell, serta failover runner otomatis.
  - Jalur WhatsApp: Slot 2 Operasional Harian (MCP internal, voice ditolak non-owner).
  - Monitor CortexCam port 8787 & 8790.
  - **Mode INTERACTIVE:** chat dua arah dengan Owner/agent internal. Routing Owner: Claude Haiku API → Groq → xAI Grok. Klien: Groq → xAI Grok (Haiku diblokir). Gemini/NVIDIA mati (opt-in `ENABLE_GEMINI`/`ENABLE_NVIDIA`). Ollama `qwen2.5:1.5b` terkunci (`ALLOW_OLLAMA_FALLBACK=false` default). Telemetri live + memori 10 turn per sesi. Aksi berdampak tetap `awaiting_approval` lewat `core/guard.py`.

## 2. Alur Eksekusi & Routing
1. `Paula` (Chief Director) menetapkan arah & prioritas -> `Bell` (Central Manager) menetapkan kebijakan & approval -> `Osso` (Hermes Router) memetakan intent & memuat skill dari `skills/` -> `Oyyo` (rutin/failover), `Gina` (coding/repair), `Hydro` (web/frontend), `Buffy` (struktur/integrasi) mengeksekusi.
2. Jika model cloud rate-limit/timeout/offline, otomatis failover ke Ollama lokal (`qwen2.5:1.5b`) dengan konteks terpusat di Orchestrator.

## 3. Guardrails & Aturan Mutlak
- **Aturan Wajib Finalisasi Kode & Laporan (Permanen):**
  - (a) Wajib `git commit` sebelum dan sesudah setiap perubahan kode. Jangan menumpuk perubahan tanpa commit.
  - (b) Dilarang memakai emoji mentah di file `.py`; wajib Unicode escape (`\uXXXX` / `\U000XXXXX`). Dilarang memakai `parse_mode="HTML"`.
  - (c) Laporan chat Telegram wajib format card checklist singkat tanpa tabel Markdown; laporan berbasis tabel wajib diekspor ke file PDF dan dikirim via `sendDocument`.
  - (d) Wajib menjalankan `python -m py_compile` sebelum restart service.
- **Fail-Closed & Approval:** `core/guard.py` dan Kill Switch wajib aktif. Dilarang mengubah file sistem, memakai API berbayar baru, atau mengirim alert eksternal (WA/Telegram) tanpa persetujuan eksplisit Owner.
- **Privasi CCTV Mutlak:** Stream RTSP 24 jam diproses lokal di STB/Mini PC; dilarang dikirim ke cloud. Hanya klip pendek hasil FFmpeg lokal yang boleh dianalisis on-demand.
- **Plan-First & Token Efficiency:** Tampilkan rencana perubahan (*plan* + daftar file terdampak) sebelum menulis kode. Gunakan `Haiku` untuk baca log/eksplorasi ringan, eskalasi ke `Sonnet 5`/`Opus` hanya untuk refactor inti/debugging berat.
- **Standar Log Terpusat:** `[STATUS] | [ACTIVE AGENT: OSSO/BELL/GINA/OYYO/PAULA/HYDRO/BUFFY] | [SKILL] | [SUMMARY]`.
  Untuk chat interaktif tambahkan kolom mode: `[STATUS] | [ACTIVE AGENT: OYYO] | [MODE: INTERACTIVE/AWAITING_APPROVAL] | [SKILL] | [SUMMARY]` (`core/log_format.write_status(..., mode=...)`).

## 4. Modul Kunci

### 4.1 PTZ 360° + Pause/Sleep (Hydro)
- Config: `config/cameras_ptz.json` — profil per kamera (xiaomi_cam1, xiaomi_cam2), protokol ONVIF, host/port dari env (tanpa password mentah), `home_position`, `sleep_position`, preset 1-3.
- Core: `core/ptz_control.py` — move 8 arah, home, zoom in/out, preset goto/save, auto-patrol 360°, mode pause/sleep (motor PTZ + AI pause). State disimpan di `logs/ptz_state.json`.
- Dashboard: `scripts/cortex_dashboard.py` — widget PTZ 360 Camera Control + tombol Pause/Sleep di kolom kiri bawah; endpoint terautentikasi `/api/ptz/status` (GET), `/api/ptz/move`, `/api/ptz/zoom`, `/api/ptz/preset`, `/api/ptz/patrol`, `/api/ptz/sleep` (POST). Polling on-demand, tanpa loop berat (ramah Intel G4400 / 8GB).

### 4.2 Per-User Privacy Schedule (CCTV)
- Config: `config/cctv_schedule.json` — jadwal nonaktif kamera global dan per-user (`user_schedules`).
- Core: `core/cctv_control.py` — `load_schedule`, `save_schedule`, `is_private_now(cam, user)`; menerapkan jendela privasi global atau per-user yang sedang aktif.
- Dashboard: panel Privacy & Controls; endpoint `/api/schedule` (GET/POST) per-user; snapshot go2rtc diblokir (403) saat privasi aktif.

### 4.3 Jaringan Lokal / NO_PROXY & _DIRECT_OPENER
- `core/handlers_internal.py`: `_LOCAL_NO_PROXY = (localhost, 127.0.0.1, 100.108.104.80)`; `_ensure_no_proxy()` menambah host ini ke env `NO_PROXY`/`no_proxy` (tanpa menimpa nilai yang ada); `_DIRECT_OPENER = build_opener(ProxyHandler({}))` mem-bypass proxy untuk panggilan lokal (go2rtc, Ollama, dashboard).
- `core/ptz_control.py`: `_DIRECT_OPENER` terpisah untuk panggilan HTTP ke kamera PTZ lokal.
- Tujuan: mencegah proxy Tailscale/Windows mengganggu komunikasi antar-service lokal.

### 4.4 Agent Oyyo Mode Interaktif (Living Interactive Agent)
- `agents/agent-oyyo.md`: persona operator lapangan (sadar waktu pagi/siang/sore/malam), gaya WA 3-5 baris, opsi tindak lanjut, guardrail, isolasi kanal.
- `core/oyyo_chat.py`: satu giliran chat. Intent `chat`/`status_query` dijawab langsung; `action_request` dipaksa `awaiting_approval` lewat `core/guard.py` + antrean `logs/pending_approval.jsonl` (tidak pernah dieksekusi modul ini). Kanal selain `agent_kerja`/`local_api`/`internal_ops` ditolak (`ISOLATION_VIOLATION`).
- `core/oyyo_telemetry.py`: snapshot baca-saja (port 8787/8790, stream go2rtc, event terakhir, jam).
- `core/session_memory.py`: memori 10 turn per `session_id` di `logs/sessions/<id>.jsonl`, dipangkas 200 baris, diredaksi.
- Routing (bila `ALLOW_CLOUD_AI=true`): Owner Claude Haiku API -> Groq -> xAI Grok; Klien Groq -> xAI Grok -> balasan template dari telemetri. Ollama hanya bila `ALLOW_OLLAMA_FALLBACK=true`. Rute aktif terlihat di `/model`.
- Uji: `python tests/test_oyyo_interactive.py`; coba manual: `python -m core.oyyo_chat --session owner --text "status mini pc" --dry-run`.

### 4.5 Layanan Telegram Agent Oyyo (Owner + Klien)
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
