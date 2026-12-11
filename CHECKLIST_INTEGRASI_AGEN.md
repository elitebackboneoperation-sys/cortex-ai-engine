# Checklist Integrasi 4 Agen (Hermes)

## Selesai
- [x] Sync dokumen arsitektur 4 agen ke repo (`CLAUDE.md`, `agents/*.md`, `config/agents_registry.yaml`, `assets/README_AVATARS.txt`).
- [x] `config/agents.json` mendapat `avatar_file` untuk tiap agen.
- [x] `agents/registry.py` mendukung `avatar_file`.
- [x] Hermes orchestrator (`agents/hermes.py`) memakai registry yang sama.
- [x] 4 avatar asli disimpan di `assets/` dari `agent.rar` Desktop Mini PC.
- [x] Dashboard Hermes dibuat di `dashboard/index.html` dan shortcut desktop.
- [x] Model cloud Tier 1 (Groq) diuji: `PLANNED`.
- [x] Failover Ollama lokal diuji: `PLANNED_FALLBACK` Tier 4.
- [x] Tugas Hermes terdaftar di Mini PC (06:30 dan 22:00).
- [x] Shortcut desktop Hermes dibuat.
- [x] Tailscale STB/Mini PC bootstrap dan auto-start dibuat.

## Belum selesai

- [ ] Hubungkan avatar ke pesan Telegram (opsional).
- [ ] Voice Print Lock belum ada implementasi nyata; perlu modul voice + uji perangkat.
- [ ] Uji jadwal nyata 06:30/22:00.
- [ ] RTSP DVR diaktifkan dan path diuji.
- [ ] Retensi Telegram >7 hari diuji setelah pesan cukup umur.

## Catatan
- Foto avatar tidak dimasukkan ke ZIP; simpan manual di `assets/`.
- Guardrails fail-closed tetap aktif.