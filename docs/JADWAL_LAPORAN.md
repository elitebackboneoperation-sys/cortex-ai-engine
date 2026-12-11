# Jadwal Laporan Klien

Status: **aktif untuk penyusunan.** Pengiriman ke klien belum aktif.

## Waktu

| Laporan | Jam | Jendela | Isi |
|---|---|---|---|
| Laporan pagi | 06.30 WIB | 06.00-08.00 | Keadaan malam tadi, status perangkat, media siap |
| Rekap malam | 22.00 WIB | 21.00-23.00 | Semua kejadian hari ini, jumlah event, catatan |

Jam dan jendela ada di `config/client_reporting.json` → `schedule`.
Di luar jendela, penjadwal menolak dengan `OUTSIDE_WINDOW`.

## Bentuk laporan

```
LAPORAN PAGI — 10-12-2026
==============================================
 Lokasi          : Rumah Klien A
 Disusun         : 06:30 WIB
 Status          : NORMAL

KEJADIAN
  Total event     : 12
  Baru            : 3
  Menunggu review : 1

PERANGKAT
  NVR/DVR         : OK
  STB             : OK
  Kamera          : 4 dari 4 hidup

MEDIA
  Klip siap       : 1 (belum dikirim)
  Frame tersimpan : 3

CATATAN
  - Pintu pagar tertutup rapat.

Langkah berikutnya: Tidak ada tindakan darurat. Pantau seperti biasa.
```

Aturan isi:
- Teks saja. Tanpa gambar di dalam laporan.
- Alamat IP dan rahasia diredaksi jadi `***`.
- Media disebut jumlahnya. Media tidak dilampirkan tanpa izin.
- Status `NORMAL` hanya bila NVR/DVR, STB, dan semua kamera hidup.

## Cara menjalankan

```
python3 report_scheduler.py --kind morning_report --dry-run
python3 report_scheduler.py --kind night_recap --emit
python3 report_scheduler.py --kind morning_report --emit --probe
```

- `--emit` menulis ke `reports/outbox/`. Tidak mengirim.
- `--probe` cek port DVR dan STB. Tanpa itu, status perangkat `BELUM DIPERIKSA`.
- `--force` hanya untuk uji di luar jendela jam.

## Pemasangan jadwal di Mini PC

```
powershell -NoProfile -File scripts\Register-HermesTasks.ps1
powershell -NoProfile -File scripts\Register-HermesTasks.ps1 -Apply
```

Tanpa `-Apply`, skrip hanya menampilkan rencana. Dengan `-Apply`, dua tugas harian
dibuat: `Hermes-LaporanPagi` (06.30) dan `Hermes-RekapMalam` (22.00).

Syarat sebelum `-Apply`:
1. Kode terbaru sudah ada di `G:\Projects\AgentOsso\cortex-ai-engine`.
2. `python` ada di PATH dan bisa mengimpor folder proyek.
3. Uji `--dry-run` di Mini PC sudah lulus.

## Yang belum ada

- Pengiriman WhatsApp/Telegram. Sekarang berkas hanya ditulis ke `reports/outbox/`.
- Sumber jumlah event. `logs/report_state.json` belum diisi otomatis, jadi angka
  event masih 0 sampai pengisi state dibuat.
- Kamera dihitung hidup hanya bila ada pemeriksaan probe.
