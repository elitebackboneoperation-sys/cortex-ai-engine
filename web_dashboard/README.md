# Cortex Cam AI — Smart CCTV Dashboard (Owner Control)

Bahasa Indonesia / English, tema gelap / terang (tombol di kanan atas), dan agent AI **Oyyo**.

## Instalasi
Butuh Python 3.10+. Untuk memotong klip di mode asli, pasang juga `ffmpeg`.

```bash
cd web_dashboard
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Buka **http://localhost:8088**. Tidak perlu internet (ikon sudah disertakan, tanpa CDN).

## Mode Demo dan Mode Asli
- **Demo**: otomatis aktif bila di folder induk belum ada `recordings/`, `config/telegram_clients.json`, atau `config/owner_password.json`. Tanpa login (hanya dari localhost), data contoh, tidak menulis ke `../config`.
- **Asli**: aktif begitu salah satu di atas ada. Wajib login Owner. Restart `app.py` setelah menambahkannya.

## Format data yang dibaca
Samakan dengan format yang dipakai bot Anda sebelum dipakai sungguhan.

| File | Format |
|---|---|
| `config/telegram_clients.json` | `{"clients":[{"chat_id":123456,"name":"Budi","role":"staff","active":true,"cameras":["cam1"]}]}` (atau list langsung). `role`: `owner` / `staff`. Field lain dipertahankan. |
| `config/mute_alert.json` | `{"muted_until": 1797480000}` (epoch detik, `0` = tidak mute). Field lain dipertahankan. |
| `config/owner_password.json` | `{"salt":"<hex>","hash":"<hex>","iterations":200000}`, atau string `pbkdf2:sha256:...` (Werkzeug) / `pbkdf2_sha256$...` (Django). |
| `config/cameras.json` (opsional) | `[{"id":"cam1","name":"Xiaomi Cam 1","location":"Front Entrance"}]` |
| `recordings/<id>/**/*.mp4` | Nama file memuat waktu mulai WITA, mis. `20261217_011200.mp4`, atau epoch 10 digit. |

Belum ada password Owner? Buat dengan:

```bash
python -c "import os,json,hashlib,getpass as g;s=os.urandom(16);p=g.getpass('Password: ');print(json.dumps({'salt':s.hex(),'iterations':200000,'hash':hashlib.pbkdf2_hmac('sha256',p.encode(),s,200000).hex()}))"
```
Simpan hasilnya sebagai `config/owner_password.json`.

## Cara kerja beberapa fitur
- **Snapshot / preview** = gambar terbaru dari `recordings/<id>/` (diperbarui tiap 15 detik), bukan streaming video.
- **Status online** = ada file baru dari kamera itu dalam 10 menit terakhir.
- **Toggle staf & snooze** menyimpan ke file JSON di atas. Efeknya berlaku bila bot membaca field yang sama (`active`, `cameras`, `muted_until`).
- **Potong & Kirim Klip** memotong dengan ffmpeg (maks. 10 menit). Terkirim ke Telegram hanya bila dua variabel di bawah diisi; kalau tidak, klip bisa diunduh dari Recent Requests.
- **Log** mencatat aksi dari dashboard. Deteksi gerakan dan heartbeat di mode demo adalah contoh; di mode asli belum terhubung ke bot.

## Pengaturan (environment variable, semua opsional)
| Variabel | Default | Fungsi |
|---|---|---|
| `OYYO_TELEGRAM_BOT_TOKEN`, `OYYO_TELEGRAM_CHAT_ID` | kosong | Kirim klip ke Telegram |
| `OYYO_DVR_GB` | `200` | Kuota DVR |
| `OYYO_ONLINE_MINUTES` | `10` | Batas dianggap offline |
| `OYYO_HOST` | `127.0.0.1` | `0.0.0.0` agar bisa dibuka dari HP |
| `OYYO_ALLOWED_HOSTS` | kosong | IP/nama Mini PC, pisahkan koma |

## Agent Oyyo
Oyyo langsung aktif di dashboard (tombol **Tanya Oyyo** di kanan bawah). Perintahnya:

| Indonesia | English | Fungsi |
|---|---|---|
| `status` | `status` | Kamera, disk, notifikasi |
| `kamera` | `cameras` | Kamera yang online |
| `disk` | `disk` | Sisa penyimpanan |
| `snooze 30m`, `snooze 2h` | sama | Matikan notifikasi sementara |
| `aktifkan` | `unmute` | Nyalakan notifikasi lagi |
| `klip cam1 16-12-2026 01:12:10 01:12:25` | `clip cam1 ...` | Potong rekaman |

Di Telegram/WhatsApp, kirim `en` atau `id` untuk ganti bahasa balasan. Klip yang diminta lewat Telegram dikirim ke chat itu; yang diminta lewat WhatsApp tersimpan di dashboard.

Semua pengaturan di bawah diisi di file `web_dashboard/.env` (salin dari `.env.example`), lalu restart `python app.py`. Jangan bagikan file `.env`.

### Telegram (sekitar 5 menit)
1. Buka @BotFather, `/newbot`, salin tokennya ke `OYYO_AGENT_TELEGRAM_TOKEN`. **Harus bot baru**: satu token tidak bisa di-polling dua program, bot lama Anda akan terganggu.
2. Cek ID Telegram Anda di @userinfobot, isi ke `OYYO_AGENT_TELEGRAM_OWNERS`.
3. Restart, lalu kirim `status` ke bot baru itu. Tidak perlu IP publik.

### WhatsApp
1. Di developers.facebook.com buat app dengan produk WhatsApp. Ambil access token, Phone Number ID, dan App Secret.
2. Isi semua variabel `OYYO_WA_*`. Webhook akan jalan di port 8089, terpisah dari dashboard.
3. Meta butuh URL HTTPS publik. Arahkan **hanya port 8089** (mis. Cloudflare Tunnel atau `tailscale funnel 8089`), lalu daftarkan `https://<domain-anda>/webhook/whatsapp` di Meta, subscribe ke `messages`.
4. Balasan bebas hanya bisa dikirim dalam 24 jam sejak Owner terakhir mengirim pesan (aturan WhatsApp).

### Jawaban AI bebas (opsional)
Isi `OYYO_AI_API_KEY` (dan bila perlu base URL serta model) agar Oyyo bisa menjawab pertanyaan di luar daftar perintah. Model hanya menerima ringkasan status; snooze dan potong klip tetap hanya lewat perintah di atas.

## Memindahkan ke Mini PC
1. Salin folder `web_dashboard/` ke folder proyek utama, sejajar dengan `config/`, `recordings/`, `core/`. Tidak ada file bot yang perlu diubah.
2. Di Mini PC (Ubuntu/Debian): `sudo apt install python3-venv ffmpeg`, lalu ikuti langkah Instalasi.
3. Buka dari HP/laptop di WiFi yang sama (ganti IP-nya):
   ```bash
   OYYO_HOST=0.0.0.0 OYYO_ALLOWED_HOSTS=192.168.1.50 python app.py
   ```
   Buka `http://192.168.1.50:8088`.
4. Agar otomatis jalan saat menyala, buat `/etc/systemd/system/oyyo-dashboard.service`:
   ```ini
   [Unit]
   Description=Cortex Cam AI Dashboard
   After=network.target

   [Service]
   User=NAMA_USER
   WorkingDirectory=/path/ke/proyek/web_dashboard
   ExecStart=/path/ke/proyek/web_dashboard/.venv/bin/python app.py
   Environment=OYYO_HOST=0.0.0.0
   Environment=OYYO_ALLOWED_HOSTS=192.168.1.50
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
   Lalu `sudo systemctl enable --now oyyo-dashboard`.

**Jangan port-forward 8088 ke internet** (belum HTTPS). Untuk akses dari luar, pakai Tailscale.
