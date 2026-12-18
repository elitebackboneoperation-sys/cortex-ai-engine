# Spesifikasi Keamanan Aksi Eksternal (notify_owner)

Status: **RANCANGAN. Tidak aktif.** Tidak ada handler eksternal yang terdaftar di `action_worker.HANDLERS`.
Dokumen ini menetapkan syarat sebelum handler eksternal boleh dibuat. Mengaktifkannya memerlukan persetujuan eksplisit user untuk setiap perubahan.

## 1. Ruang lingkup

Aksi eksternal adalah setiap aksi yang mengirim data keluar dari Mini PC: pesan WhatsApp, notifikasi, panggilan API, atau unggah berkas. Aksi ini dianggap berisiko tinggi karena dampaknya tidak bisa ditarik kembali.

Aksi pertama yang dicakup adalah `notify_owner` (memberi tahu pemilik tentang event `motion_detected`).

## 2. Alur guard (urutan wajib)

Setiap entri antrean harus lolos semua tahap berikut, berurutan. Gagal di tahap mana pun berarti berhenti dan dicatat.

| # | Tahap | Syarat lolos | Status jika gagal |
|---|---|---|---|
| 1 | Mode | `--execute` diberikan | `DRY_RUN_ACTION_PLANNED` |
| 2 | Persetujuan umum | `--approve` diberikan (`requires_approval=True`) | `BLOCKED_NEEDS_APPROVAL` |
| 3 | Konfirmasi per entri | `--confirm-external <event_id>` cocok dengan `event_id` entri | `BLOCKED_NEEDS_EXTERNAL_CONFIRM` |
| 4 | Validasi payload | Lolos semua aturan di bagian 4 | `FAILED` (alasan dicatat) |
| 5 | Kill switch | Konfigurasi `external_actions_enabled` bernilai `true` | `BLOCKED_KILL_SWITCH` |
| 6 | Handler | Handler terdaftar di `HANDLERS` | `NO_HANDLER` |
| 7 | Eksekusi | Handler dipanggil; pengecualian ditangkap | `EXECUTED` atau `FAILED` |

Catatan urutan:
- Tahap 6 (handler) dicek setelah tahap 1 sampai 5. Dengan demikian, tanpa handler, aksi eksternal tidak pernah menyentuh jaringan, dan pengujian bisa membuktikannya.
- Tahap 5 (kill switch) default `false`. Artinya, sekalipun handler terdaftar, tidak ada pengiriman sampai saklar dinyalakan secara sadar.

## 3. Konfirmasi per entri (`--confirm-external`)

- `--approve` bersifat umum. `--confirm-external <event_id>` bersifat spesifik: hanya berlaku untuk satu entri.
- Konfirmasi harus berisi `event_id` yang sama persis. Tidak ada wildcard, tidak ada "semua".
- Konfirmasi tidak tersimpan. Setiap run membutuhkan konfirmasi baru.
- `event_review.py approve --confirm` **tidak** sama dengan konfirmasi eksternal. Yang pertama memindahkan entri ke antrean. Yang kedua mengizinkan pengiriman keluar.

## 4. Validasi payload (wajib sebelum tahap 5)

Payload pesan dibangun dari data internal, bukan dari input bebas. Validasi:

1. **event_id**: format UUID v4 (36 karakter, heksadesimal dan tanda hubung).
2. **camera_id**: pola `^[a-z0-9-]{3,32}$`. Hanya kamera yang terdaftar di konfigurasi.
3. **channel**: harus ada di daftar izin (`config/whatsapp_mcp_rules.json`). Jalur `klien_api_resmi` dan `pribadi` memerlukan persetujuan tambahan.
4. **recipient**: harus ada di daftar penerima yang disetujui user. Nomor tidak boleh diisi dari teks bebas.
5. **panjang pesan**: maksimal 280 karakter setelah format. Pesan yang lebih panjang ditolak, tidak dipotong diam-diam.
6. **konten**: tanpa token, password, path berkas, atau isi kunci. Pemeriksaan pola dilakukan sebelum kirim.
7. **batas laju**: maksimal 1 notifikasi per camera per 10 menit, dan maksimal 20 per hari. Melewati batas berarti `FAILED` dengan alasan `RATE_LIMITED`.
8. **idempotensi**: `event_id` yang sudah terkirim tidak dikirim ulang.

## 5. Persetujuan eksplisit user

Berlaku untuk perubahan apa pun pada aksi eksternal:

- Mengaktifkan handler eksternal.
- Mengubah daftar penerima atau jalur.
- Menyalakan kill switch.
- Mengubah batas laju atau aturan validasi.

Persetujuan harus diberikan dalam pesan langsung dari user. Persetujuan untuk satu perubahan tidak berlaku untuk perubahan lain.

## 6. Kill switch

- Lokasi: konfigurasi `external_actions_enabled` (default `false`). Disimpan di `config/`, bukan di kode.
- Dimatikan secara default. Dinyalakan hanya setelah persetujuan user.
- Menonaktifkan kill switch menghentikan semua aksi eksternal segera, tanpa perlu mengubah kode.

## 7. Pencatatan (audit)

- Setiap keputusan dicatat lewat `write_log("action_worker", ...)`: `event_id`, `action`, status, dan waktu.
- Isi pesan dan nomor penerima **tidak** dicatat di log umum. Cukup hash atau identifier.
- Tidak ada token, password, atau isi kunci di log. Pengecualian ditulis hanya sebagai nama tipe.

## 8. Mode dry-run wajib

- Sebelum pengiriman nyata, handler harus bisa menghasilkan pratinjau pesan tanpa mengirim.
- Pratinjau dicatat dengan status `DRY_RUN_ACTION_PLANNED`.
- Pengujian produksi pertama hanya boleh berupa dry-run.

## 9. Persyaratan pengujian sebelum aktif

Semua harus lolos di folder sementara, dengan jaringan diblokir:

- Setiap status di bagian 2 tercakup oleh uji.
- Konfirmasi salah atau kosong menghasilkan `BLOCKED_NEEDS_EXTERNAL_CONFIRM`.
- Kill switch mati menghasilkan `BLOCKED_KILL_SWITCH` meskipun semua tahap lain lolos.
- Payload tidak valid menghasilkan `FAILED`, dan antrean tidak diubah.
- Batas laju dan idempotensi teruji.
- Tidak ada panggilan jaringan selama uji. Pengujian harus memverifikasi ini dengan penghitung panggilan, bukan asumsi.

## 10. Aturan suara

- Respons suara hanya untuk pemilik utama.
- Pengirim suara selain pemilik menghasilkan `VOICE_REJECTED_NON_OWNER`, sesuai `core/guard` dan gateway WhatsApp.

## 11. Keputusan desain (final untuk v1)

### 11.1 Penyedia pengiriman: WhatsApp MCP, satu jalur

- Penyedia tunggal: `whatsapp_mcp` (gateway yang sudah ada di `whatsapp_mcp_gateway.py`).
- Tidak ada penyedia lain di v1 (tanpa email, tanpa Telegram, tanpa panggilan API langsung).
- **Jalur yang diizinkan untuk `notify_owner`: hanya `agent_kerja`.** Jalur `klien_api_resmi` dan `pribadi` dikecualikan dari notifikasi otomatis.
- **Aturan tambahan:** di `config/whatsapp_mcp_rules.json`, jalur `agent_kerja` punya `requires_explicit_approval: false`. Untuk aksi eksternal, aturan itu **diabaikan**. Setiap pengiriman tetap butuh `--approve` dan `--confirm-external <event_id>`.
- Status sampai MCP aktif: `QUEUED_FOR_MCP_DISPATCH`. Tidak ada pesan yang dikirim.

### 11.2 Kill switch `external_actions_enabled`

- **Lokasi:** `config/external_actions.json`, kunci `external_actions_enabled`. File ini sudah dibuat dengan nilai `false`.
- **Bukan** environment variable. Perubahan harus terlihat di riwayat berkas dan membutuhkan persetujuan user.
- **Fail closed:** jika file hilang, tidak bisa dibaca, atau nilainya bukan `true` yang tegas, aksi eksternal diblokir dengan `BLOCKED_KILL_SWITCH`.
- Dibaca setiap kali worker berjalan, bukan sekali saat startup, sehingga mematikannya langsung berlaku.
- **Implementasi:** `core/external_config.py` (`load_external_config`) dipanggil `action_worker.run()` sekali per run. Hanya JSON `true` yang mengaktifkan. Alasan: `MISSING`, `UNREADABLE`, `INVALID_JSON`, `INVALID_STRUCTURE`, `NOT_BOOLEAN`, `DISABLED`, `OK`. Kill switch mati menghasilkan `BLOCKED_KILL_SWITCH` dengan alasan dicatat. Aksi internal tidak terpengaruh.
- Urutan pengecekan untuk aksi eksternal di worker: konfirmasi (tahap 3) lalu kill switch (tahap 5) lalu handler (tahap 6). Tanpa konfirmasi, status tetap `BLOCKED_NEEDS_EXTERNAL_CONFIRM`.
- Saat ini `notify_owner` belum punya handler, sehingga tetap `NO_HANDLER` walau kill switch aktif (uji G1).

### 11.3 Format allowlist penerima

- Penerima direferensikan lewat **alias**, bukan nomor telepon. Nomor tidak pernah disimpan di repo, log, atau output.
- Format setiap entri di `config/external_actions.json` → `recipients`:

```json
{
  "alias": "owner",
  "channel": "agent_kerja",
  "number_ref": "env:CORTEX_OWNER_NUMBER",
  "allowed_cameras": ["cam-xiaomi-01"]
}
```

- `alias`: `^[a-z0-9-]{2,32}$`, unik.
- `channel`: harus ada di `channels_allowed`.
- `number_ref`: hanya format `env:<NAMA_VARIABEL>`. Nilai nomor dibaca dari User environment variable di Mini PC, seperti token. Nilai tidak dicetak dan tidak ditulis ke log.
- `allowed_cameras`: daftar `camera_id` yang boleh memicu notifikasi ke penerima ini. Kosong berarti tidak ada.
- Penerima yang tidak ada di allowlist ditolak dengan `FAILED` (`RECIPIENT_NOT_ALLOWED`).
- Saat ini `recipients` kosong. Tidak ada penerima yang bisa dikirimi apa pun.

### 11.4 Yang masih menjadi keputusan user

- Mengisi `recipients` dan membuat variabel `CORTEX_OWNER_NUMBER` (hanya user yang tahu nomornya).
- Mengubah `external_actions_enabled` menjadi `true`. Ini hanya dilakukan setelah handler dibuat, diuji, dan disetujui.
- Menambahkan jalur atau penyedia baru di luar v1.
