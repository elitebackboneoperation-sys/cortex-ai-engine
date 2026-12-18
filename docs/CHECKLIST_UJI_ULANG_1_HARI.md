# Checklist Uji Ulang 1 Hari (Draf)

Status dokumen: DRAF. Dibuat setelah persetujuan user untuk menyimpan checklist ke `docs/`.
Tanggal pengecekan terakhir: 8 Des 2026 (sore).

## Guardrail (wajib dipertahankan)
- [x] `external_actions_enabled: false` (config/external_actions.json)
- [x] `recipients: []` (config/external_actions.json)
- [x] MCP / WhatsApp / Telegram tidak diaktifkan
- [x] Scheduled Task `CortexCam-IngestReceiver` tidak diubah
- [x] Tidak ada `--approve` yang dijalankan
- [x] Tidak ada file kode atau konfigurasi yang diubah saat uji ini

## 1. Receiver dan Scheduled Task
- [x] Port 8787 `LISTEN` di `0.0.0.0`, PID 11852 (python, mulai 6 Des 02:53:45)
- [x] Task State: Running. Trigger logon + PT5M. `MultipleInstances = IgnoreNew`
- [ ] `LastTaskResult` 2147946720 (0x800710E0): kemungkinan instance baru dilewati karena receiver lama masih berjalan. **BELUM TERVERIFIKASI.**
- [x] PID 3264: tidak berjalan (tidak perlu tindakan)

## 2. Pemrosesan event
- [x] `logs/ingested_events.jsonl`: 0 byte. Belum ada event masuk.
- [x] `logs/event_consumer_state.json`: `offset 0`
- [x] `event_pending.jsonl` dan `action_queue.jsonl`: kosong
- [x] Dry-run `python event_consumer.py` (tanpa `-I`, tanpa `--execute`): **LULUS.** Output `baris baru: 0 | offset 0 -> 0 | state tidak disimpan (dry-run)`. Exit 0.
- [x] `python event_review.py list` (tanpa `-I`): **LULUS.** PENDING 0, ANTREAN AKSI 0. Exit 0.
- Catatan: uji awal dengan `-I` gagal karena `-I` mengabaikan folder skrip di sys.path. Tidak ada log atau file yang berubah pada kedua uji.

## 3. Audit log
- [x] `logs/router.log` (5 Des 08:27): fallback tier 4 saat Ollama offline; tier 1 saat API disetujui
- [x] `logs/runner.log` (5 Des 08:24): DRY_RUN_OK, BLOCKED_NEEDS_APPROVAL, lalu APPROVED_EXECUTED
- [x] `logs/whatsapp_mcp.log` (5 Des 08:29): DRY_RUN_DRAFT_READY dan VOICE_REJECTED_NON_OWNER
- [x] **Status "Potong klip CCTV" 5 Des 08:24:45** (`APPROVED_EXECUTED`, `approved: true`): **disetujui untuk uji manual** (konfirmasi user, 8 Des 2026).

## 4. Perangkat
| Perangkat | Alamat | Status | Catatan |
|---|---|---|---|
| Mini PC (hostname) | - | Hidup | Hostname `DESKTOP-OMBA5HB`. Belum terbukti sebagai Mini PC 600. |
| Ollama | 127.0.0.1:11434 | Hidup, **model kosong** | Endpoint merespons. Daftar model 0. `qwen2.5:1.5b` kemungkinan belum dipasang. |
| DVR Hikvision | 192.168.1.132 | Hidup (HTTP 200) | Ping OK. Stream video belum diverifikasi. |
| Kamera Xiaomi | 192.168.1.66 | **PERANGKAT MATI / OFFLINE - PERLU DICEK LAGI** | Ping OK, HTTP port 80 tidak merespons. Kemungkinan kamera hanya RTSP. Belum ada video. Kondisi terakhir: belum ada event. |
| STB ZTE B860H | 192.168.1.130 | Ping OK | Belum diperiksa layanan edge. |
| Laptop "HYPE" | - | Tidak diketahui | Tidak ada di proyek atau config. |
| HDD / drive | - | Belum diperiksa | - |

## 5. Konfigurasi model
- [x] `config/routing_tiers.json`: tier 4 = `qwen2.5:1.5b`. Tidak ada 7b atau 3b.
- [ ] Pasang atau verifikasi `qwen2.5:1.5b` di Ollama. **Butuh persetujuan terpisah.**

## Hal yang masih terbuka
1. Penyebab 0x800710E0 perlu konfirmasi.
2. Kamera Xiaomi `192.168.1.66`: **PERANGKAT MATI / OFFLINE - PERLU DICEK LAGI.**
3. Identitas "Laptop HYPE" dan model Mini PC 600.
4. Model Ollama `qwen2.5:1.5b` belum terpasang (perlu persetujuan terpisah).
