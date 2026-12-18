# Handler Aksi (Action Handlers)

Status:
- `record_internal_notice`: **aktif** (terdaftar di `action_worker.HANDLERS`). Internal-only, tanpa jaringan.
- `notify_owner`: **tidak aktif**. Eksternal. Tidak ada handler terdaftar.

## Alur pipeline

```
STB (edge_ingest_client.py)
  -> POST /ingest   (receiver: token X-Ingest-Token, batas 64 KB, 413 jika lebih)
  -> logs/ingested_events.jsonl
  -> event_consumer.py --execute            (hanya baris baru; consumer TIDAK pernah menyetujui)
       motion_detected  -> BLOCKED_NEEDS_APPROVAL -> logs/event_pending.jsonl
       internal_check   -> QUEUED_FOR_ACTION      -> logs/action_queue.jsonl
  -> event_review.py approve <id> --confirm <id>  (hanya untuk entri pending)
       -> logs/action_queue.jsonl (QUEUED_FOR_ACTION)
  -> action_worker.py --execute [--approve] [--confirm-external <id>]
       -> handler terdaftar -> EXECUTED / ALREADY_DONE / FAILED
       -> tanpa handler     -> NO_HANDLER
```

Antrean (`action_queue.jsonl`) bersifat append-only. Worker tidak mengubah status di dalamnya. Hasil eksekusi dicatat di `logs/action_worker.log`.

## Prinsip wajib

1. **Guard dulu.** Handler dipanggil hanya jika `core.guard.decide()` menghasilkan `APPROVED`.
2. **Default aman.** Tanpa `--execute` tidak ada efek samping. Dry-run hanya mencatat rencana.
3. **Consumer tidak pernah menyetujui.** Aksi yang butuh persetujuan hanya bisa disetujui lewat `event_review.py --confirm`.
4. **Panggilan jaringan hanya di handler `external=True`**, dan hanya dengan `--confirm-external <event_id>` per entri.
5. **Idempotensi.** Handler yang sudah pernah berhasil mengembalikan `ALREADY_DONE`, tidak menjalankan ulang.
6. **Kegagalan tidak menghapus antrean.** Handler yang gagal menghasilkan `FAILED` dan hanya nama exception yang dicatat.
7. **Tidak mencetak rahasia.** Token, password, dan isi kunci tidak pernah masuk log atau output.

## Tabel status

Status yang dihasilkan modul pipeline. Semua status dicatat ke log masing-masing file.

| Status | Dihasilkan oleh | Arti | Efek |
|---|---|---|---|
| `RECORDED_ONLY` | consumer | Event tanpa pemetaan aksi (misalnya `door_open`) | Tidak ada antrean |
| `INVALID_JSON` | consumer, worker | Baris ingest/antrean tidak bisa di-parse | Dilewati. Worker mencatat jumlahnya sekali per run |
| `DRY_RUN_ACTION_PLANNED` | consumer, worker | Mode dry-run (tanpa `--execute`) | Tidak ada perubahan file |
| `BLOCKED_NEEDS_APPROVAL` | consumer (`--execute`), worker (`--execute` tanpa `--approve`) | Aksi butuh persetujuan | Consumer: ke pending. Worker: entri tetap di antrean |
| `QUEUED_FOR_ACTION` | consumer (`--execute`, aksi tanpa persetujuan) | Masuk antrean, belum dieksekusi | Entri ditulis ke `action_queue.jsonl` |
| `BLOCKED_NEEDS_EXTERNAL_CONFIRM` | worker | Aksi eksternal tanpa `--confirm-external <event_id>` yang cocok | Handler tidak dipanggil |
| `BLOCKED_KILL_SWITCH` | worker | Aksi eksternal, kill switch `external_actions_enabled` bukan `true` (alasan di `kill_switch_reason`) | Handler tidak dipanggil. Dibaca ulang tiap run |
| `NO_HANDLER` | worker | Tidak ada handler terdaftar untuk aksi itu | Tidak ada efek samping |
| `EXECUTED` | worker | Handler berhasil dijalankan | Efek sesuai handler |
| `ALREADY_DONE` | worker | Handler mengembalikan `ALREADY_DONE` (idempotensi) | Tidak ada efek baru |
| `FAILED` | worker | Handler melempar exception | Antrean tidak diubah. Hanya nama exception yang dicatat |
| `REJECTED` | event_review | Event pending ditolak manual | Dibuang dari pending |

## Spesifikasi handler

| Field | Arti |
|---|---|
| `requires_approval` | `True` untuk aksi berdampak tinggi. Diteruskan ke `decide()` |
| `external` | `True` jika memanggil jaringan atau layanan pihak ketiga |
| `input` | Field dari entri antrean: `event_id`, `camera_id`, `event` |
| `output` | Tempat hasil ditulis (berkas dan kunci log) |
| `idempotency_key` | Kunci untuk mencegah eksekusi ganda |
| `on_failure` | Status `FAILED`, antrean tidak diubah |

Spesifikasi per aksi ada di `action_worker.SPECS`. Aksi yang tidak dikenal diperlakukan paling ketat (`requires_approval=True`, `external=True`).

## Handler aktif: `record_internal_notice`

- **Kode:** `core/handlers_internal.py`. Terdaftar di `action_worker.HANDLERS` atas persetujuan user.
- `external`: `False`. Tidak ada jaringan.
- `requires_approval`: `False`. Berjalan dengan `--execute` saja. Hanya menulis satu baris lokal.
- **Pemicu:** event `internal_check` dari STB (`Check-Ingest.ps1 -SendTest -Event internal_check`).
- **Output:** `logs/internal_notices.log`, ditulis lewat `write_log("internal_notices", ...)`.
- **Idempotensi:** kunci `event_id`. Pemanggilan ulang mengembalikan `ALREADY_DONE`.
- **Membatalkan:** hapus baris terkait dari `internal_notices.log`.

## Handler yang belum aktif: `notify_owner`

Aksi ini berdampak tinggi karena mengirim pesan ke pihak luar. Syarat sebelum diaktifkan:

- `external=True`, `requires_approval=True`. Setiap pengiriman butuh `--approve` dan `--confirm-external <event_id>`.
- Hanya lewat jalur WhatsApp MCP yang aturannya ada di `config/whatsapp_mcp_rules.json`.
- Selama integrasi MCP belum aktif, status yang benar adalah `QUEUED_FOR_MCP_DISPATCH`. Tidak ada pesan yang dikirim.
- Respons suara hanya untuk pemilik. Pengirim lain mendapat `VOICE_REJECTED_NON_OWNER`.

## Hal yang belum diputuskan

- Apakah hasil eksekusi ditulis ke `logs/action_results.jsonl` terpisah (rekomendasi), atau ditandai di antrean.
- Apakah `record_internal_notice` tetap perlu `--execute` setiap kali, atau boleh berjalan terjadwal.

## Menjalankan pengujian

```
python tests\run_pipeline_tests.py
```

Semua artefak uji ditulis ke folder sementara dan dihapus otomatis. Skrip membandingkan daftar dan ukuran file `logs\` produksi sebelum dan sesudah.
