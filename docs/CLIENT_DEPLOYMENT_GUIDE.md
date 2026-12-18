# Panduan Instalasi Lapangan CortexCam (Pilot)

## 1. Persiapan unit Mini PC
1. Pastikan Windows, Python, dan service berjalan.
2. Jalankan `scripts/check_client_readiness.py` untuk memastikan kesehatan awal.

## 2. Salin konfigurasi site klien
1. Salin `config/client_site_template.json` menjadi `config/client_site.json`.
2. Isi identitas lokasi, daftar kamera (RTSP/ONVIF/MiIO), dan hak akses user.
3. Salin `.env.client.example` menjadi `.env` dan isi nilainya (PIN, URL kamera, token).
4. Jangan commit berkas `.env`.

## 3. IP statis kamera
1. Tetapkan IP statis untuk setiap kamera di router lokal.
2. Perbarui `CAM*_RTSP_URL` / `CAM*_MIIO_IP` di `.env`.
3. Uji koneksi dengan `scripts/check_client_readiness.py`.

## 4. Auto-start & self-healing
1. Pastikan Task Scheduler berisi task CortexCam (Dashboard, IngestReceiver, MotionWatcher, go2rtc, Watchdog).
2. Watchdog berjalan berkala untuk restart layanan yang mati.

## 5. Verifikasi akhir
1. Jalankan `tests/test_whatsapp_router.py` dan `tests/test_cortex_whatsapp_integration.py`.
2. Jalankan `scripts/check_client_readiness.py`.
3. Pastikan semua lulus sebelum unit dibawa ke lokasi klien.
