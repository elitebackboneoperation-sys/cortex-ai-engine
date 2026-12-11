# Skill: Router Teks (Tier 1 Groq)
- Tugas router hanya teks: pilih agen, pilih skill, pilih tier. Tidak mengirim gambar, frame, atau klip.
- Muat skill lain on-demand. Jangan memuat semua skill sekaligus.
- Setiap keputusan dicatat dengan `core.log_format.format_line` ke log `hermes`.
- Aksi berdampak (restart, ubah config, kirim notifikasi) wajib lewat `core/guard.py` dengan `--execute` dan `--approve`.
- Kalau kuota habis atau kunci tidak ada, lanjut ke tier berikutnya. Jangan mengulang panggilan yang sama lebih dari 2 kali.
