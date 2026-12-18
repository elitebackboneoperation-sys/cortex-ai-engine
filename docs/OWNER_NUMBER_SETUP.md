# Panduan Pengisian CORTEX_OWNER_NUMBER (User Environment)

Status: **panduan saja**. Dokumen ini tidak mengaktifkan `notify_owner` dan tidak mengubah `external_actions_enabled` (tetap `false`).

Acuan: `docs/EXTERNAL_ACTIONS_SPEC.md` bagian 11.3 dan 11.4.

## 1. Prinsip

- Nomor pemilik **tidak pernah** ditulis di repository, berkas konfigurasi, log, atau output.
- Nomor disimpan sebagai User environment variable `CORTEX_OWNER_NUMBER` di Mini PC, sama seperti `CORTEX_INGEST_TOKEN`.
- `config/external_actions.json` hanya merujuk nama variabel lewat `"number_ref": "env:CORTEX_OWNER_NUMBER"`. Nilainya tidak pernah dibaca atau dicetak oleh kode ini.
- Hanya user yang mengetahui nomornya. Agent tidak boleh meminta, menebak, atau menyimpan nomor.

## 2. Pengisian (dilakukan user sendiri)

Jalankan di PowerShell pada akun Windows yang menjalankan receiver. Ganti `<NOMOR_ANDA>` dengan nomor pemilik. Jangan tempel perintah ini ke chat atau log.

```powershell
[Environment]::SetEnvironmentVariable('CORTEX_OWNER_NUMBER', '<NOMOR_ANDA>', 'User')
```

Catatan:
- Format nomor (misalnya dengan atau tanpa `+` dan kode negara) harus sesuai yang dipakai gateway WhatsApp MCP. Pastikan hal ini dikonfirmasi sebelum handler dibuat.
- Proses yang sudah berjalan tidak melihat variabel baru. Tutup terminal baru, atau restart receiver, agar nilai terbaca.
- Verifikasi keberadaan variabel tanpa menampilkan nilainya:

```powershell
[bool][Environment]::GetEnvironmentVariable('CORTEX_OWNER_NUMBER', 'User')
```

Hasil `True` berarti variabel ada. Jangan menampilkan nilainya dengan perintah apa pun.

## 3. Mengisi allowlist (keputusan user)

Setelah variabel diisi, user dapat menambahkan penerima ke `config/external_actions.json` → `recipients`. Entri harus mengikuti bentuk ini:

```json
{
  "alias": "owner",
  "channel": "agent_kerja",
  "number_ref": "env:CORTEX_OWNER_NUMBER",
  "allowed_cameras": ["cam-xiaomi-01"]
}
```

Aturan:
- `alias`: `^[a-z0-9-]{2,32}$`, unik.
- `channel`: harus ada di `channels_allowed` (saat ini hanya `agent_kerja`).
- `allowed_cameras`: daftar kamera yang boleh memicu notifikasi ke penerima ini. Kosong berarti tidak ada.
- Saat ini `recipients` kosong, sehingga tidak ada penerima yang bisa dikirimi apa pun.

Validasi bentuk entri dapat diperiksa dengan `core/recipient_allowlist.py` (`validate_recipients`). Modul ini belum dipanggil oleh `action_worker`.

## 4. Yang tetap dikunci

| Item | Nilai sekarang | Siapa yang boleh mengubah |
|---|---|---|
| `external_actions_enabled` | `false` | User, setelah handler diuji dan disetujui |
| Handler `notify_owner` | belum terdaftar | User, setelah persetujuan eksplisit |
| `recipients` | kosong | User |
| `CORTEX_OWNER_NUMBER` | belum diisi oleh agent | User |

## 5. Menghapus nilai

```powershell
[Environment]::SetEnvironmentVariable('CORTEX_OWNER_NUMBER', $null, 'User')
```

Setelah dihapus, `env:CORTEX_OWNER_NUMBER` tidak lagi bisa dibaca dan penerima tersebut otomatis tidak aktif.
