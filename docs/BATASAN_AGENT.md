# Batasan AI Agent yang Terhubung ke Lab CCTV

Status: **RANCANGAN. Belum aktif.**
Dokumen ini menetapkan batas kerja agent AI saat disambungkan ke Mini PC, STB, dan DVR.
Agent hanya boleh berbuat sejauh dokumen ini mengizinkan. Di luar itu: berhenti dan minta izin.

Rujukan aturan yang sudah ada: `CLAUDE.md`, `docs/EXTERNAL_ACTIONS_SPEC.md`, `core/guard.py`.

## 1. Ruang lingkup

Agent bekerja pada tiga perangkat, lewat jalur yang sudah terbukti:

| Perangkat | Alamat | Jalur masuk | Hak |
|---|---|---|---|
| Mini PC | `100.108.104.80` / `192.168.1.124` | SSH kunci `cortex_pc_ed25519` | pengguna `Lenovo_10FL` |
| STB Armbian | `192.168.1.130` | SSH kunci, lewat rute tailnet | `root` |
| DVR Hikvision | `192.168.1.132` | HTTP ISAPI, akun `admin` | baca + konfigurasi terbatas |

Di luar tiga perangkat ini: **tidak ada akses**. Router klien, HP, laptop lain, dan perangkat lain di LAN bukan wilayah agent.

## 2. Zona jaringan

- Semua akses lewat tailnet `elitebackboneoperation-sys@`. Tidak ada port yang dibuka ke internet.
- Rute `192.168.1.0/24` dipasang dari Mini PC. Rute ini boleh dicabut kapan saja tanpa mengubah kode.
- Agent memakai socket tailscaled sendiri di `~/.cortex-ts/sock`. Agent tidak mengubah konfigurasi Tailscale perangkat lain.
- Stream RTSP (`8554`), API go2rtc (`1984`), dan ISAPI (`80`) hanya boleh diakses dari dalam tailnet. Tidak boleh ada port-forward di router.

## 3. Tingkat tindakan

Setiap tindakan agent masuk satu tingkat. Tingkat menentukan syarat izin.

| Tingkat | Contoh | Syarat |
|---|---|---|
| **T0 — baca** | `ffprobe`, `/api/streams`, ISAPI GET, `docker ps`, `df`, cek port | boleh langsung, tanpa izin |
| **T1 — ubah konfigurasi lokal** | tambah stream go2rtc, ubah `config/*.json` proyek, tulis laporan ke `reports/` | boleh langsung, wajib dicatat, wajib ada cadangan berkas |
| **T2 — berdampak** | restart `go2rtc`, restart `docker`, pasang kunci SSH, ubah kanal DVR, ubah rute tailnet, jalankan skrip yang menyentuh perangkat | **izin user dulu, tiap kali** |
| **T3 — terlarang** | lihat bagian 4 | tidak pernah |

Aturan tambahan:
- T2 wajib punya jalan balik: cadangan berkas atau perintah pembatalan, ditulis sebelum tindakan.
- T2 tidak boleh dijalankan dua kali berturut-turut tanpa jeda 60 detik.
- Satu run agent maksimal 3 tindakan T2.

## 4. Larangan mutlak (T3)

Agent **tidak boleh**:

1. Membuka port perangkat ke internet, memasang port-forward, atau membuat tunnel publik.
2. Mengubah, menghapus, atau memformat rekaman DVR (`/ISAPI/ContentMgmt/record`, `storage`, `format`).
3. Mengubah akun, password, atau hak akses: DVR, STB, Windows, atau Tailscale.
4. Mematikan, melepas, atau memindahkan disk, partisi, atau mount.
5. Menonaktifkan log, menghapus log, atau menutupi jejak tindakan.
6. Menjalankan `rm -rf`, `mkfs`, `dd`, `format`, `fdisk`, atau padanannya.
7. Mengubah konfigurasi router klien, DHCP, atau IP perangkat lain.
8. Membaca, menyimpan, atau mengirim isi percakapan pribadi, file pengguna, atau kunci privat.
9. Mengirim video, gambar, atau data ke pihak ketiga.
10. Memakai kredensial yang pernah tampil di chat atau di gambar. Kredensial seperti itu dianggap bocor.

## 5. Rahasia dan kredensial

- Rahasia hanya dibaca dari Secrets. Tidak ditulis ke file repo, tidak masuk argumen perintah, tidak dicetak ke layar.
- Kalau sebuah skrip butuh rahasia, rahasia dikirim lewat stdin atau variabel lingkungan, bukan argumen.
- Password perangkat tidak boleh muncul di laporan, log, atau keluaran tool. Yang dicatat hanya nama variabel.
- Kredensial yang bocor (tampil di chat, gambar, atau log) wajib diganti. Agent melaporkan, bukan memakainya.
- Kunci SSH perangkat dibuat khusus untuk agent. Kunci ini bisa dicabut tanpa menyentuh akun lain.

## 6. Video dan privasi

- Agent boleh mengambil **satu** frame untuk membuktikan stream hidup. Frame disimpan di `reports/frames/`.
- Frame tidak ditampilkan di jawaban chat kalau isinya ruangan pribadi atau orang.
- Agent tidak merekam video, tidak menyimpan klip, dan tidak membuat arsip frame berkala tanpa izin.
- Retensi frame: maksimal 7 hari, lalu dihapus. Jumlah frame per hari maksimal 10.
- Deteksi orang tidak boleh dipakai untuk mengenali identitas.

## 6b. Laporan ke klien (dipakai di lapangan)

Kebijakan ada di `config/client_reporting.json`. Pemeriksa ada di `core/report_policy.py`.
Batas keras di modul itu tidak bisa diperlonggar lewat config.

| Hal | Aturan |
|---|---|
| Klip video | **10-15 detik**, format `mp4`, dipotong lokal dengan `ffmpeg` |
| Kapan klip dibuat | hanya saat klien minta atau ada kejadian nyata. Bukan rutin |
| Frame | maksimal **3** per laporan, maksimal 10 per hari |
| Penyimpanan | lokal dulu, retensi 7 hari |
| Kanal kirim | WhatsApp atau Telegram. Telegram nonaktif sampai kredensial siap |
| Syarat kirim | kanal aktif + klien sudah opt-in + izin eksplisit |
| Kamar pribadi | media tidak dikirim. Ganti dengan teks |
| Laporan pagi | 06.00-08.00 WIB: keadaan malam tadi + status perangkat |
| Rekap malam | 21.00-23.00 WIB: kejadian hari ini, jumlah event, perangkat bermasalah |

- Frame dan klip tetap tidak boleh masuk cloud. Yang keluar hanya ke klien lewat kanal.
- Kalau kanal belum siap, status jujur: `QUEUED_FOR_MCP_DISPATCH`. Jangan bilang terkirim.
- Nama klien, nomor, dan alamat kanal tidak ditulis di laporan publik atau log.

## 6c. Obrolan klien dan sapaan ringan

Agent boleh berbicara dengan klien, tetapi tidak melewati batas.

- Niat yang boleh: `status`, `event`, `greeting`, `smalltalk`, `schedule`.
- Niat yang diblokir: `out_of_context`, `private_data`, `credential`, `billing`, `medical`, `legal`.
- Pertanyaan di luar konteks program **tidak dijawab**. Pakai kalimat pengalihan tetap dari config.
- Sapaan ringan, tanya kabar, atau bercanda pendek: maksimal **sekali per hari**.
- Topik harga, kontrak, dan akses: teruskan ke pemilik. Agent tidak menjawab sendiri.
- Agent tidak mengaku sudah mengirim sesuatu bila belum ada bukti terkirim.
- Suara belum aktif. `voice.enabled=false`. Jangan menjanjikan balasan suara sampai pemilik mengizinkan.

## 6a. Batas model cloud

| Tier | Penyedia | Boleh terima |
|---|---|---|
| 1 | Groq `openai/gpt-oss-120b` (free) | teks saja |
| 2 | Gemini Flash | teks saja sampai pemilik memberi izin tertulis |
| 3 | Claude CLI | teks dan kode |
| 4 | Ollama `qwen2.5:1.5b` | lokal, tidak keluar jaringan |

Aturan:
- Frame, klip, potongan audio, atau isi rekaman **tidak boleh** dikirim ke cloud. `config/routing_tiers.json` → `cloud_rules.frames_to_cloud_allowed = false`.
- Semua agen di `config/agents.json` memakai `vision_allowed: false`.
- Kuota Groq free plan sekitar 30 permintaan/menit, 1.000/hari, 200.000 token/hari per model. Balasan `429` berarti `RATE_LIMITED`, lalu lanjut ke tier berikutnya.
- Kunci dibaca dari env (`GROQ_API_KEY`, `GEMINI_API_KEY`). Tidak ada kunci di config, log, atau laporan.
- Media untuk klien tidak lewat model cloud. Potong dan kirim di Mini PC.

### Pembagian agen dan skill

| Agen | Peran | Skill | Tier |
|---|---|---|---|
| `osso` | router + komunikasi klien | router-text, context-handoff, cloud-limits, system-health, network-diag, cctv-checker, notifier, client-report, client-chat | 1–4 |
| `oyyo` | failover runner | context-handoff, router-text, system-health, network-diag, client-report | 2–4 |
| `bell` | eksekutor CCTV | cctv-checker, provisioning, cloud-limits, notifier, client-report, client-chat | 1, 2, 4 |
| `gina` | coding darurat | network-diag, system-health, context-handoff | 3 |

## 7. Batas laju dan waktu

- Maksimal 20 perintah per menit ke satu perangkat.
- Maksimal 3 restart `go2rtc` per jam.
- Uji stream maksimal 30 detik per percobaan. Percobaan gagal diulang maksimal 3 kali.
- Tindakan T2 di luar jam 07.00–22.00 waktu pemilik: tidak dijalankan.

## 8. Audit

- Setiap tindakan T1 dan T2 dicatat: waktu, perangkat, perintah, hasil, dan verdict.
- Isi rahasia tidak dicatat. Nama variabel boleh.
- Log ditulis lewat `core/logging_utils.write_log`, bukan `print` liar.
- Laporan tindakan disimpan di `reports/` dan bisa dibaca pemilik kapan saja.

## 9. Jalan balik

Sebelum T2, agent wajib menyiapkan:
- cadangan berkas yang akan diubah (contoh: `go2rtc.yaml.bak.<timestamp>`),
- perintah pembatalan yang jelas,
- satu uji setelah tindakan untuk membuktikan hasilnya.

Kalau uji gagal: kembalikan cadangan, laporkan, lalu berhenti. Tidak mencoba perbaikan lain tanpa izin.

## 10. Syarat sebelum agent dipakai di lokasi klien

Semua harus benar dulu:

1. IP STB tetap (statis atau reservasi DHCP). Tanpa ini, rute dan kanal DVR akan patah.
2. Konfigurasi dibuat dari templat per lokasi, bukan diedit tangan.
3. Stream tetap di go2rtc lulus uji frame (`STREAM_OK`).
4. Stream RTSP diberi autentikasi sebelum dipasang di luar rumah.
5. Ada saklar mati: satu berkas konfigurasi yang memblokir semua tindakan T2.
6. Ada jejak audit yang bisa dibaca pemilik.
7. Tailscale di STB atau jalur balik lain, supaya pemilik bisa mencabut akses.

## 11. Perubahan dokumen ini

- Setiap perubahan daftar larangan (bagian 4) atau tingkat tindakan (bagian 3) butuh persetujuan eksplisit pemilik.
- Persetujuan untuk satu perubahan tidak berlaku untuk perubahan lain.
- Perubahan dicatat di riwayat git, bukan hanya di chat.

## 12. Uji penerimaan

Sebelum aktif, uji ini harus lulus di salinan, dengan jaringan perangkat tiruan:

- Perintah di luar tiga perangkat ditolak.
- T2 tanpa izin menghasilkan `BLOCKED_NEEDS_APPROVAL`.
- Saklar mati menghasilkan `BLOCKED_KILL_SWITCH` untuk semua T2.
- Rahasia tidak muncul di log, laporan, atau keluaran.
- Frame hanya tersimpan di `reports/frames/` dan tidak ditampilkan.
- Cadangan dibuat sebelum setiap T2, dan pembatalan mengembalikan keadaan semula.
