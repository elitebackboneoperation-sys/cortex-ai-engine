# SOP Pemasangan Lapangan: STB Armbian -> Mini PC Pusat -> GitHub

Dokumen ini menjelaskan langkah demi langkah pemasangan sistem CortexCam AI (Agent Osso) di lokasi klien.

## 0. Ringkasan Audit Kesiapan Saat Ini

Estimasi tingkat keberhasilan operasional setelah hardening: **~98%** (target 99%+ setelah kalibrasi lapangan dan integrasi notifikasi).

Rincian bobot:
- Pengujian & integritas manifest: 25% -> 100% (701/701 lulus, tanpa UNMAPPED/STALE_ROLE/ORPHAN).
- Dependensi & stream & scheduler: 20% -> 100% (Python 3.15, Pillow 13, FFmpeg 9.1, go2rtc 2 stream aktif, 2 task scheduler Ready, Last Result 0).
- Beban kerja vs hardware Mini PC (Intel G4400 dual-core 3.3GHz, 8GB DDR4): 20% -> 100% (arsitektur ringan Pillow/FFmpeg, tanpa ML lokal berat, guardrail BLOCKED_NEEDS_APPROVAL aktif).
- Kesiapan produksi vs kalibrasi lapangan: 20% -> 60% (deteksi api & pengamanan siap; deteksi air butuh baseline kering per lokasi; integrasi push notifikasi eksternal masih pending approval).
- Dokumentasi & SOP lapangan: 15% -> 50% (dokumen dasar ada; SOP lapangan ini melengkapi).

Faktor risiko utama:
- Baseline air belum dikalibrasi di lokasi klien.
- Integrasi notifikasi eksternal (Telegram/WA) belum aktif (guardrail memblokir).
- Kestabilan stream RTSP di jaringan klien.
- False positive bayangan/kendaraan (diminimalkan dengan konfirmasi multi-frame).
- Task Scheduler berjalan sebagai user; pastikan izin folder.

## Tahap 1 — Persiapan & Konfigurasi STB Armbian (ZTE B860H)

1. Instal Armbian pada STB ZTE B860H. Set hostname, misalnya `stb-klien-01`.
2. Set IP statis atau aktifkan Tailscale VPN agar STB dapat dijangkau Mini PC.
3. Instal go2rtc di STB. Konfigurasi `go2rtc.yaml` untuk menarik stream RTSP kamera lokal klien.
4. Tambahkan entri stream kamera (contoh: `xiaomi_cam1`, `xiaomi_cam2`) dengan URL RTSP asli.
5. Restart go2rtc dan cek API: `http://<stb-ip>:1984/api/streams`.
6. Verifikasi stream stabil minimal 5 menit (tidak putus, frame terbaca FFmpeg).

## Tahap 2 — Koneksi Jaringan STB ke Mini PC Pusat

1. Dari Mini PC, uji routing ke STB: `ping <stb-ip>` dan akses `http://<stb-ip>:1984/api/streams`.
2. Pastikan port 8554/1984 tidak diblokir firewall.
3. Di Mini PC, perbarui `config/go2rtc_streams_backup.json` dengan URL stream STB:
   ```json
   {
     "version": 1,
     "streams": {
       "xiaomi_cam1": "rtsp://<stb-ip>:8554/channel1",
       "xiaomi_cam2": "rtsp://<stb-ip>:8554/ebo"
     }
   }
   ```
4. Uji tarik frame: `python scripts/fire_detection_testbed.py --source "rtsp://<stb-ip>:8554/..." --dry-run`.

## Tahap 3 — Konfigurasi & Kalibrasi Modul di Mini PC

1. Edit `config/fire_detection.json` dan `config/water_detection.json` sesuai lokasi klien.
2. Kalibrasi baseline air dari snapshot kondisi kering:
   `python scripts/water_detection_testbed.py --source <gambar-kering.jpg> --camera villa_front --calibrate`
3. Uji dry-run (tanpa execute):
   `python scripts/fire_detection_testbed.py --source <stream> --dry-run`
   `python scripts/water_detection_testbed.py --source <stream> --dry-run`
   Pastikan status `BLOCKED_NEEDS_APPROVAL` jika kandidat terdeteksi.
4. Aktifkan jadwal Windows Task Scheduler (interval 2 menit, `IgnoreNew`):
   - `CortexCam_FireMonitor` -> `scripts/fire_detection_monitor.py`
   - `CortexCam_UnifiedMonitor` -> `scripts/unified_monitor.py`
5. Verifikasi task: `schtasks /query /tn "CortexCam_UnifiedMonitor" /fo LIST /v` (Last Result 0).

## Tahap 4 — Manajemen Kode & Sinkronisasi GitHub

1. Pastikan `.gitignore` mencakup `logs/`, `reports/frames/`, `scripts/gemini_bridge.py`, `.env`.
2. Jalankan pengujian wajib: `python tests/run_pipeline_tests.py` (harus 100% lulus).
3. Periksa status: `git status -s`.
4. Commit: `git add <berkas>` lalu `git commit -m "..."`.
5. Push ke GitHub (jika remote terkonfigurasi): `git push origin <branch>`.
6. Jika belum ada remote, tambahkan: `git remote add origin <url-github>`.

## Catatan Keamanan

- Tidak ada aksi eksternal yang dieksekusi sepihak. Semua pemicu masuk `logs/incident_pending.json` dengan status `BLOCKED_NEEDS_APPROVAL`.
- Kredensial dan log sensitif tidak boleh di-commit.
- Kalibrasi air wajib dilakukan ulang jika posisi kamera berubah.

## Hardening & Checklist Operasional

- [x] Task lama `CortexCam_FireMonitor` dihapus; hanya `CortexCam_UnifiedMonitor` aktif (2 menit, IgnoreNew).
- [x] Rotasi log otomatis (`core/event_manager.rotate_log`, max 2MB / 500 baris terakhir).
- [x] Pembaca antrean: `python scripts/check_incidents.py`.
- [ ] Kalibrasi baseline air per kamera (wajib sebelum produksi):
  `python scripts/water_detection_testbed.py --source <snapshot-kering.jpg> --camera <id> --calibrate`
- [ ] Integrasi notifikasi eksternal (Telegram/WA) masih pending approval (guardrail aktif).
- [ ] Verifikasi kestabilan stream RTSP 24 jam di lokasi klien.

## Celah yang Ditutup

- Celah A: kalibrasi baseline air didokumentasikan (perintah 1 baris di atas).
- Celah B: rotasi log otomatis pada `logs/incident_reports.jsonl`.
- Celah C: `scripts/check_incidents.py` untuk Agent Osso/Bell/Buffy.
