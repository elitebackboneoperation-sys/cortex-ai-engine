# Format Laporan Pagi & Review Event (Draf)

Status: DRAF. Belum diimplementasikan. Belum ada kode yang menghasilkan laporan ini.
Dasar: `core/executive_status.py` (status gabungan) dan `event_review.py` (list/approve/reject).

## Definisi Prioritas 1 (disetujui user, Agenda #3)
- Prioritas 1 adalah **laporan internal / review event**. Tidak mengirim apa pun keluar.
- Status `core/executive_status.py` (saat ini BLOCKED) boleh dicantumkan sebagai informasi bahwa notifikasi eksternal belum aktif.
- Status tersebut **bukan syarat kelulusan** Prioritas 1.

## Aturan keamanan
- Hanya ID, angka, dan kode status. Tanpa token, password, secret, nomor telepon, alias penerima, atau isi pesan.
- Read-only: tidak menulis file, tidak mengubah Scheduled Task, tidak menjalankan `--approve`.
- Guardrail wajib ditampilkan: `external_actions_enabled`, jumlah `recipients`, dan jumlah approve (selalu 0 untuk laporan otomatis).
- Perangkat mati/offline/tidak merespons: tandai `PERANGKAT MATI / OFFLINE - PERLU DICEK LAGI` beserta kondisi terakhir.

## Template

```
LAPORAN PAGI — <tanggal>
Status gabungan : <ATTENTION | BLOCKED | READY_FOR_REVIEW>
Receiver 8787   : <LISTEN | PERANGKAT MATI / OFFLINE - PERLU DICEK LAGI> (PID <n>)
Task receiver   : <State> | Last result: <kode> (<arti singkat>)
Event masuk     : <n> baru | pending: <n> | antrean aksi: <n>
Guardrail       : external_actions_enabled=<false>, recipients=<0>, approve=<0>
Perangkat:
  - DVR 192.168.1.132   : <status>
  - Kamera 192.168.1.66 : <status>
  - Ollama (fallback)   : <hidup/mati>, model terpasang: <n>
Anomali         : <daftar singkat atau "tidak ada">
Langkah berikutnya: <satu kalimat>
```

## Arti status gabungan (dari `core/executive_status.py`)
- `ATTENTION`: rantai tidak sehat, invariant audit gagal, atau notify aktif (pelanggaran).
- `BLOCKED`: rantai sehat, tetapi prasyarat belum terpenuhi. Notifikasi tidak aktif.
- `READY_FOR_REVIEW`: rantai sehat, keputusan GO, notify tidak aktif. Siap ditinjau user, tidak ada yang diaktifkan.

## Hal yang belum ada
- Modul pembuat laporan belum dibuat.
- Pengujian event terkendali belum dijalankan. Menunggu persetujuan "ya" terpisah.
- Penyebab `LastTaskResult` 0x800710E0 masih indikasi (kemungkinan `IgnoreNew`), belum terbukti.
