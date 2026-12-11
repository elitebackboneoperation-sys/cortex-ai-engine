# Skill: Batas Kuota Cloud
- Tier 1 Groq free plan: sekitar 30 permintaan/menit, 1.000/hari, 200.000 token/hari per model. Angka ini bisa berubah; cek halaman Limits akun.
- Kalau balasan 429: berhenti, catat `RATE_LIMITED`, lalu lanjut ke tier berikutnya. Jangan mencoba ulang lebih dari 2 kali.
- Kalau kunci env tidak ada: `API_KEY_MISSING`, langsung lanjut tier berikutnya.
- Teks saja ke cloud. Frame, klip, dan isi rekaman tetap lokal. Ini aturan tetap, bukan pilihan.
- Jangan menaruh kunci di config, log, laporan, atau argumen perintah.
