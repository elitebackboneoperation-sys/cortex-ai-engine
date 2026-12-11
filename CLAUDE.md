# CLAUDE.md — CortexCam AI / Agent Osso (Hermes Engine)
Repo Lokasi: `G:\Projects\AgentOsso\cortex-ai-engine`
Revisi: 10 Desember 2026 (Sinkronisasi 4-Agent Utama + Agent Mami Dipisah Belakang)

## 1. Tim 4-Agent Utama & Pembagian Peran
- **Agent Bell (Central Manager & Otak Keputusan):**
  - Model: Gemini 4 Hydrogen (Paid) / Grok.
  - Peran: Pengambil keputusan strategis, pertimbangan risiko, evaluasi hasil, approval eskalasi, CS klien kompleks (teks), dan sapaan/cek kabar terukur.
- **Agent Osso (Personal Assistant & Hermes Router):**
  - Model: Hermes Agent Framework + DeepSeek + Ollama lokal (offline fallback).
  - Peran: Asisten pribadi utama Owner/Admin (Voice Print Lock), router awal di Mini PC (`192.168.1.124`) & STB Armbian (`192.168.1.130`), pemuat *heavy skills* on-demand.
- **Agent Gina (Eksekutor Coding & Emergency Repair):**
  - Model: Claude Code CLI (`Claude Sonnet 5` / `Claude Opus`) + Token Saver (`CodeGraph`, `RTK`, `Headroom`, `Caveman Prompting`).
  - Peran: Modifikasi/pembangunan modul Python/Bash (`event_consumer.py`, `core/guard.py`, FFmpeg/RTSP), debugging darurat lintas file.
- **Agent Oyyo (Operational Worker, Log Parser & Failover Runner):**
  - Model: Gemini Flash / Grok Fast / Ollama Lokal (`qwen2.5:1.5b`).
  - Peran: Tugas rutin bervolume tinggi (log check 30 menit, parsing MikroTik/Ruijie/Armbian, ping health check), CS klien rutin bersama Bell, serta failover runner otomatis.
- **Agent Mami (Dipisah Belakang):**
  - Dipisahkan dari jalur produksi/server belakang; khusus interaksi personal/pendampingan terpisah di luar ekosistem 4 agen inti.

## 2. Alur Eksekusi & Routing
1. `Bell` (Central Manager) menetapkan arah & persetujuan kebijakan -> `Osso` (Hermes Router) memetakan intent & memuat skill dari `skills/` -> `Oyyo` (rutin/failover) atau `Gina` (coding/repair).
2. Jika model cloud rate-limit/timeout/offline, otomatis failover ke Ollama lokal (`qwen2.5:1.5b`) dengan konteks terpusat di Orchestrator.

## 3. Guardrails & Aturan Mutlak
- **Fail-Closed & Approval:** `core/guard.py` dan Kill Switch wajib aktif. Dilarang mengubah file sistem, memakai API berbayar baru, atau mengirim alert eksternal (WA/Telegram) tanpa persetujuan eksplisit Owner.
- **Privasi CCTV Mutlak:** Stream RTSP 24 jam diproses lokal di STB/Mini PC; dilarang dikirim ke cloud. Hanya klip pendek hasil FFmpeg lokal yang boleh dianalisis on-demand.
- **Plan-First & Token Efficiency:** Tampilkan rencana perubahan (*plan* + daftar file terdampak) sebelum menulis kode. Gunakan `Haiku` untuk baca log/eksplorasi ringan, eskalasi ke `Sonnet 5`/`Opus` hanya untuk refactor inti/debugging berat.
- **Standar Log Terpusat:** `[STATUS: SUCCESS/FAILED] | [ACTIVE AGENT: OSSO/BELL/GINA/OYYO] | [SKILL: NAME] | [SUMMARY]`
