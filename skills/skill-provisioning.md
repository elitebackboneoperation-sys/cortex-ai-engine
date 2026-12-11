# Skill: Provisioning Lokasi Klien
- Sebelum mencolok STB ke router klien, pastikan IP STB tetap: statis atau reservasi DHCP.
- Satu berkas lokasi mengisi: subnet, IP kamera klien, kredensial kamera (lewat env), IP DVR, dan nama stream.
- Jalankan urutan: cek port, tulis `go2rtc.yaml` dari templat, restart `go2rtc`, uji frame (`STREAM_OK`), lalu isi kanal DVR.
- Setiap perubahan config wajib punya cadangan bertanda waktu dan perintah pembatalan.
- Jangan menyalakan akses dari internet. Akses hanya lewat tailnet.
- Kalau uji frame gagal, kembalikan cadangan dan berhenti. Jangan mengubah DVR.
